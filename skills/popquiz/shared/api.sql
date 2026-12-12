-- Server-side translation of py-fsrs 6.3.4 defaults, 90% retention.
-- Copyright (c) 2022 Open Spaced Repetition. See FSRS-LICENSE.
-- api.sql is installed together with schema.sql in a new private schema.
alter table popquiz_private.cards enable row level security;
alter table popquiz_private.reviews enable row level security;
alter table popquiz_private.migration enable row level security;
alter table popquiz_private.reviews add column prior_revision bigint,
    add column due_after double precision;
create unique index one_transition on popquiz_private.reviews(card_id,prior_revision)
    where prior_revision is not null;

create function popquiz_private.advance(card jsonb, grade int, at_time timestamptz, jitter float8)
returns jsonb language plpgsql immutable strict security invoker
set search_path=pg_catalog set timezone='UTC' as $$
declare
    s float8 := (card->>'stability')::float8;
    d float8 := (card->>'difficulty')::float8;
    phase int := (card->>'state')::int;
    step_no int := (card->>'step')::int;
    days int := floor(extract(epoch from (at_time-(card->>'last_review')::timestamptz))/86400);
    factor float8 := power(0.9::float8,-1/0.1542::float8)-1;
    recall float8;
    delay bigint;
    span int;
    delta float8;
    lo int;
    hi int;
begin
    if grade not between 1 and 4 or phase not in (1,2,3) or jitter<0 or jitter>=1 then
        raise exception 'invalid scheduling input';
    end if;
    if s is null then
        s := (array[0.212,1.2931,2.3065,8.2956])[grade];
        d := greatest(1,least(10,7.4133-exp(0.8334::float8*(grade-1))));
    else
        if days<1 then
            s := s*greatest(case when grade=1 then 0 else 1 end,
                exp(0.5425::float8*(grade-3+0.0912))*power(s,-0.0658));
        else
            recall := power(1+factor*days/s,-0.1542);
            if grade=1 then
                s := least(1.4835*power(d,-0.0614)*(power(s+1,0.2629)-1)*exp((1-recall)*1.6483),
                           s/exp(0.5425::float8*0.0912));
            else
                s := s*(1+exp(1.8722::float8)*(11-d)*power(s,-0.1666)*(exp((1-recall)*0.796)-1)
                     *(case grade when 2 then 0.6014 when 4 then 1.8729 else 1 end));
            end if;
        end if;
        s := greatest(0.001,s);
        d := greatest(1,least(10,0.001*(7.4133-exp(0.8334::float8*3))+
                  0.999*(d-(10-d)*3.0194*(grade-3)/9)));
    end if;

    if grade=1 then
        phase := case when phase=1 then 1 else 3 end;
        step_no := 0;
        delay := case when phase=1 then 60 else 600 end;
    elsif phase=1 and grade=2 and step_no in (0,1) then
        delay := case when step_no=0 then 330 else 600 end;
    elsif phase=1 and grade=3 and step_no=0 then
        step_no := 1;
        delay := 600;
    elsif phase=3 and grade=2 and step_no=0 then
        delay := 900;
    else
        phase := 2;
        step_no := null;
        span := greatest(1,least(36500,round(s/factor*factor)));
        if span>=3 then
            delta := 1.0::float8 + 0.15::float8*(least(span,7)-2.5)
                     + 0.1::float8*greatest(least(span,20)-7,0)
                     + 0.05::float8*greatest(span-20,0);
            hi := least(36500,round(span+delta));
            lo := least(hi,greatest(2,round(span-delta)));
            span := floor(jitter*(hi-lo+1)+lo);
        end if;
        delay := span*86400::bigint;
    end if;
    return card || jsonb_build_object('state',phase,'step',step_no,'difficulty',d,
        'stability',s,'last_review',at_time,'due',at_time+delay*interval '1 second');
end $$;

create function popquiz_private.capture(label text,taught boolean)
returns bigint language plpgsql security invoker set search_path=pg_catalog set timezone='UTC' as $$
declare
    cid bigint;
    deadline timestamptz := clock_timestamp()+interval '10 minutes';
    abc constant text := 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
begin
    if label is null or length(btrim(label)) not between 1 and 180 or taught is null then
        raise exception 'invalid concept';
    end if;
    insert into popquiz_private.cards(concept) values(btrim(label)) on conflict do nothing;
    select id into strict cid from popquiz_private.cards
        where translate(concept,abc,lower(abc collate "C")) collate "C" =
              translate(btrim(label),abc,lower(abc collate "C")) collate "C" for update;
    if taught then
        update popquiz_private.cards set due_epoch=extract(epoch from deadline),
            fsrs_json=jsonb_build_object('card_id',-cid,'state',1,'step',0,'difficulty',null,
                'stability',null,'last_review',null,'due',deadline)::text
            where id=cid and fsrs_json is null;
    end if;
    return cid;
end $$;

create function popquiz_private.next_card()
returns table(card_id bigint,concept text,revision bigint,due_at timestamptz)
language sql stable security invoker set search_path=pg_catalog as $$
    select id,concept,revision,to_timestamp(due_epoch) from popquiz_private.cards
    where due_epoch<=extract(epoch from now())::float8 order by due_epoch,id limit 1
$$;

create function popquiz_private.grade(cid bigint,expected bigint,mark text,rid uuid)
returns table(event_id bigint,revision bigint,due_at timestamptz,passed boolean)
language plpgsql security invoker set search_path=pg_catalog set timezone='UTC' as $$
declare
    c popquiz_private.cards%rowtype;
    prev popquiz_private.reviews%rowtype;
    stamp timestamptz;
    val int := array_position(array['Again','Hard','Good','Easy'],mark);
    is_retry boolean := mark in ('RetryFail','RetryPass');
    ok boolean := mark not in ('Again','RetryFail');
    updated jsonb;
begin
    if rid is null or expected is null or mark is null or (val is null and not is_retry) then
        raise exception 'invalid grade';
    end if;
    select * into strict c from popquiz_private.cards where id=cid for update;
    select * into prev from popquiz_private.reviews where request_id=rid;
    if found then
        if prev.card_id<>cid or prev.prior_revision<>expected or prev.passed<>ok
           or prev.rating<>(case when is_retry then 'retry' else mark end) then
            raise exception 'request ID reused';
        end if;
        return query select prev.event_id,expected+1,to_timestamp(prev.due_after),ok;
        return;
    end if;
    if c.revision<>expected or c.fsrs_json is null then raise exception 'stale or untaught card'; end if;
    stamp := clock_timestamp();
    if is_retry then
        select * into prev from popquiz_private.reviews r where r.card_id=cid order by r.event_id desc limit 1;
        if not found or prev.passed then raise exception 'no pending retry'; end if;
    else
        if c.due_epoch>extract(epoch from stamp)::float8 then raise exception 'card not due'; end if;
        updated := popquiz_private.advance(c.fsrs_json::jsonb,val,stamp,random());
        c.fsrs_json := updated::text;
        c.due_epoch := extract(epoch from (updated->>'due')::timestamptz);
    end if;
    update popquiz_private.cards set fsrs_json=c.fsrs_json,due_epoch=c.due_epoch,
        revision=expected+1 where id=cid;
    return query insert into popquiz_private.reviews as r
        (card_id,reviewed_epoch,rating,passed,request_id,prior_revision,due_after)
        values(cid,extract(epoch from stamp),case when is_retry then 'retry' else mark end,
               ok,rid,expected,c.due_epoch)
        returning r.event_id,expected+1,to_timestamp(r.due_after),r.passed;
end $$;
revoke all on all functions in schema popquiz_private from public;
