(()=>{
 const settings=document.getElementById('panel-settings');if(!settings||settings.querySelector('#db-backup-status'))return;
 const card=document.createElement('section');card.id='db-backup-status';card.style.cssText='margin:20px 0;padding:18px;border:1px solid #dbe3e9;border-radius:16px;background:#fff;color:#344256;font-size:13px;line-height:1.7;box-sizing:border-box';settings.append(card);
 const labels={ok:'백업 완료',failed:'백업 실패',stale:'백업 지연',never:'백업 기록 없음',unavailable:'상태 확인 불가'};
 const escape=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const when=v=>v&&Number.isFinite(Date.parse(v))?new Date(v).toLocaleString('ko-KR',{timeZone:'Asia/Seoul',hour12:false})+' KST':'없음';
 function render(data){
  const rows=[['거래데이터 백업',data,'01:05'],['회원데이터 백업',data.members||{},'01:08'],['코드 백업',data.code||{},'01:10']];
  card.innerHTML='<strong style="font-size:16px">백업 내역</strong><p style="margin:6px 0 12px;color:#66758a">'+escape(data.storage_notice||'서버 내 암호화 백업')+'</p>'+rows.map(([name,d,time])=>{
   const count=d.database_count?'DB '+Number(d.database_count)+'개':d.file_count?'파일 '+Number(d.file_count)+'개':'';
   const check=d.integrity==='ok'?' · 무결성 정상':d.secret_scan==='passed'?' · 비밀정보 검사 통과':'';
   return '<div style="border-top:1px solid #e4e9ee;padding:12px 0"><strong>'+name+'</strong> <span style="color:'+(d.status==='ok'?'#147a67':'#b45309')+'">'+escape(labels[d.status]||labels.unavailable)+'</span><div>마지막 성공: '+escape(when(d.last_success))+'</div><small style="color:#66758a">매일 '+time+' KST'+(count?' · '+count:'')+check+(d.github?.status==='ok'?' · GitHub 백업 완료: '+escape(when(d.github.last_success)):'')+'</small></div>';
  }).join('');
 }
 async function refresh(){if(document.hidden)return;try{const r=await fetch('/v1/backup/status',{credentials:'same-origin',cache:'no-store',signal:AbortSignal.timeout(10000)});if(!r.ok)throw Error();render(await r.json());}catch(e){render({status:'unavailable'});}}
 refresh();setInterval(refresh,60000);document.addEventListener('visibilitychange',refresh);
})();
