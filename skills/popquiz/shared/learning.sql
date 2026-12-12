-- Add once after api.sql. No backfill from unclassified grades.
create table popquiz_private.evidence (
 event_id bigint primary key references popquiz_private.reviews(event_id),
 skill text not null,
 variant int not null,
 issue text check(issue in ('confusion','units','causality','overgeneralization','procedure','boundary'))
);
alter table popquiz_private.evidence enable row level security;
revoke all on popquiz_private.evidence from public;

create function popquiz_private.lesson(cid bigint default null, avoid bigint default null)
returns table(card_id bigint,concept text,revision bigint,due_at timestamptz,
 skill text,variant int,focus text,independent_passes bigint)
language sql stable security invoker set search_path=pg_catalog as $$
 with chosen as (
   select c.* from popquiz_private.cards c where c.due_epoch is not null and
   ((cid is null and c.due_epoch<=extract(epoch from now())) or c.id=cid)
   order by (c.id=avoid),c.due_epoch,c.id limit 1
 ), history as (
   select e.*,r.passed from chosen c join popquiz_private.reviews r on r.card_id=c.id
   join popquiz_private.evidence e using(event_id) where r.affects_schedule
 ), levels as (
   select s.name,s.n,count(h.event_id) attempts,count(*) filter(where h.passed) wins,
    max(h.event_id) recent,max(h.event_id) filter(where h.passed) last_win
   from unnest(array['recall','explain','apply','design','teach']) with ordinality s(name,n)
   left join history h on h.skill=s.name group by s.name,s.n
 ), target as (
   select * from levels order by (recent is not null and recent is distinct from last_win) desc, recent nulls first,n limit 1
 )
 select c.id,c.concept,c.revision,to_timestamp(c.due_epoch),t.name,
   (t.attempts%4)::int,
   (select h.issue from history h where h.skill=t.name and h.issue is not null
      and h.event_id>coalesce(t.last_win,0) order by h.event_id desc limit 1),t.wins
 from chosen c cross join target t
$$;

create function popquiz_private.assess(cid bigint,expected bigint,mark text,rid uuid,diagnosis text)
returns table(event_id bigint,revision bigint,due_at timestamptz,passed boolean)
language plpgsql security invoker set search_path=pg_catalog as $$
declare plan record; receipt record; existing bigint;
begin
 perform 1 from popquiz_private.cards where id=cid for update;
 select r.event_id into existing from popquiz_private.reviews r where request_id=rid;
 if diagnosis is not null and mark<>'Again' then raise exception 'diagnose first misses only'; end if;
 select * into plan from popquiz_private.lesson(cid);
 select * into strict receipt from popquiz_private.grade(cid,expected,mark,rid);
 if existing is null then
   insert into popquiz_private.evidence values(receipt.event_id,plan.skill,plan.variant,diagnosis);
 elsif not exists(select 1 from popquiz_private.evidence e where e.event_id=existing
                  and e.issue is not distinct from diagnosis) then
   raise exception 'request metadata mismatch';
 end if;
 return query select receipt.event_id,receipt.revision,receipt.due_at,receipt.passed;
end $$;
revoke all on function popquiz_private.lesson(bigint,bigint),popquiz_private.assess(bigint,bigint,text,uuid,text) from public;
