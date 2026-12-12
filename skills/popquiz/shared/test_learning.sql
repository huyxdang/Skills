-- Only run inside a disposable transaction after loading all definitions.
do $$
declare cid bigint; p record; rid uuid:=gen_random_uuid(); i int;
begin
 cid:=popquiz_private.capture('synthetic test',true);
 update popquiz_private.cards set due_epoch=0 where id=cid;
 perform popquiz_private.assess(cid,0,'Again',rid,'units');
 perform popquiz_private.assess(cid,0,'Again',rid,'units');
 perform popquiz_private.assess(cid,1,'RetryPass',gen_random_uuid(),null);
 select * into strict p from popquiz_private.lesson(cid);
 if p.focus is distinct from 'units' or p.skill<>'recall' or p.variant<>1 or p.independent_passes<>0 then raise exception 'retry'; end if;
 for i in 1..5 loop
   update popquiz_private.cards set due_epoch=0 where id=cid;
   select * into strict p from popquiz_private.lesson(cid);
   if p.skill<>(array['recall','explain','apply','design','teach'])[i] then raise exception 'order'; end if;
   perform popquiz_private.assess(cid,p.revision,'Good',gen_random_uuid(),null);
 end loop;
 select * into strict p from popquiz_private.lesson(cid);
 if p.focus is not null or p.skill<>'recall' or p.independent_passes<>1 then raise exception 'resolution'; end if;
end $$;
