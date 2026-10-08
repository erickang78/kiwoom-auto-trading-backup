"""Owner-only invitation UI and local provisioning control client."""
import http.client
import json
import socket

SOCKET_PATH = '/run/moa-provision/control.sock'


class LocalConnection(http.client.HTTPConnection):
    def __init__(self):
        super().__init__('localhost', timeout=8)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET_PATH)


def provisioning_request(method, path, payload=None):
    connection = LocalConnection()
    try:
        connection.request(method, path, json.dumps(payload) if payload is not None else None,
                           {'Content-Type': 'application/json'})
        response = connection.getresponse()
        body = response.read(65537)
        if len(body) > 65536:
            raise ValueError('invalid provisioning response')
        return response.status, json.loads(body)
    finally:
        connection.close()


def admin_page():
    return '''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>사용자 초대</title><style>
body{font-family:system-ui;background:#f2f5f8;color:#142236;margin:0}main{max-width:680px;margin:24px auto;padding:0 16px 40px}section{background:white;border:1px solid #e3e9ef;border-radius:18px;padding:22px;margin:16px 0}h1{font-size:26px}h2{font-size:19px}label{display:block;margin:12px 0 6px}input,button{box-sizing:border-box;padding:12px;font:inherit;border-radius:10px}input{width:100%;border:1px solid #cdd8e3}button{border:0;background:#147a67;color:white;font-weight:700;cursor:pointer;margin:12px 6px 0 0}button:disabled{opacity:.5;cursor:wait}p,small{color:#59697d;line-height:1.6}a{color:#176f62}.user{border-top:1px solid #e3e9ef;padding:13px 0}.code{overflow-wrap:anywhere;font-family:monospace;background:#eef7f4;border-radius:10px;padding:14px}#result[hidden]{display:none}</style></head><body><main><p><a href="/#settings">← 설정</a></p><h1>사용자 초대</h1><section><h2>새 사용자 준비</h2><p>사용자별 계좌 연결 환경을 자동으로 준비하고 초대 코드를 발급합니다. 초대받은 사람은 자신의 ID와 비밀번호로 가입할 수 있어요.</p><form id="invite-form" method="post" action="/admin/users/invite"><label for="password">현재 관리자 로그인 비밀번호</label><input id="password" name="password" type="password" autocomplete="current-password" required><button id="create" type="submit">사용자 초대</button></form><p id="status" role="status"></p><small>자동매매는 비활성화된 상태로 시작합니다.</small></section><section id="result" hidden><h2>초대 준비 완료</h2><p>아래 가입 주소와 초대 코드를 초대할 사람에게 직접 전달해 주세요. 코드는 한 번만 사용할 수 있으며 24시간 동안 유효합니다.</p><p>가입 주소: <a id="signup"></a></p><div class="code" id="invite-code"></div><button type="button" id="copy">초대 안내 복사</button><p id="expires"></p></section><section><h2>등록된 사용자</h2><div id="users">확인 중…</div></section></main><script>
const form=document.querySelector('#invite-form'),status=document.querySelector('#status'),create=document.querySelector('#create'),result=document.querySelector('#result');let currentJob=sessionStorage.getItem('moa-invite-job'),requestId=sessionStorage.getItem('moa-invite-request');
function busy(value){create.disabled=value;document.querySelectorAll('.reissue').forEach(b=>b.disabled=value)}
async function list(){try{const r=await fetch('/admin/users/list'),v=await r.json();if(!r.ok)throw Error();const box=document.querySelector('#users');box.replaceChildren();for(const user of v.users){const row=document.createElement('div');row.className='user';const title=document.createElement('strong');title.textContent=user.username;row.append(title);const info=document.createElement('p');info.textContent=user.enabled?'가입 완료':user.managed?'가입 대기':'기존 초대 계정';row.append(info);if(!user.enabled&&user.managed){const b=document.createElement('button');b.type='button';b.className='reissue';b.textContent='초대 코드 다시 발급';b.onclick=()=>submit('reissue',user.tenant_id);row.append(b)}box.append(row)}}catch(e){document.querySelector('#users').textContent='사용자 목록을 불러오지 못했습니다.'}}
async function poll(job){busy(true);let attempts=0;const tick=async()=>{try{const r=await fetch('/admin/users/job?id='+encodeURIComponent(job));const v=await r.json();if(r.ok&&v.status==='completed'){document.querySelector('#invite-code').textContent=v.invite_code;const link=document.querySelector('#signup');link.href=location.origin+'/signup';link.textContent=link.href;document.querySelector('#expires').textContent='유효기한: '+new Date(v.expires_at*1000).toLocaleString('ko-KR');result.hidden=false;status.textContent='전용 환경과 계좌 조회 API가 준비됐습니다.';sessionStorage.removeItem('moa-invite-job');sessionStorage.removeItem('moa-invite-request');currentJob=null;requestId=null;busy(false);await list();return}if(r.ok&&v.status==='failed'){status.textContent=v.message||'초대를 준비하지 못했습니다. 잠시 후 다시 시도해 주세요.';sessionStorage.removeItem('moa-invite-job');sessionStorage.removeItem('moa-invite-request');currentJob=null;requestId=null;busy(false);await list();return}}catch(e){}if(++attempts<120){setTimeout(tick,1500)}else{status.textContent='준비 상태를 확인 중입니다. 화면을 새로고침하면 이어서 확인합니다.';busy(false)}};tick()}
async function submit(action='create',tenant=''){if(!form.reportValidity())return;busy(true);result.hidden=true;status.textContent='전용 환경을 준비하고 있어요…';requestId=requestId||crypto.randomUUID();sessionStorage.setItem('moa-invite-request',requestId);try{const body=new URLSearchParams({password:document.querySelector('#password').value,_csrf:form.querySelector('[name=_csrf]').value,action,tenant_id:tenant,request_id:requestId});const r=await fetch('/admin/users/invite',{method:'POST',body}),v=await r.json();if(!r.ok){status.textContent=v.message||'초대를 준비하지 못했습니다.';if(r.status===400||r.status===401||r.status===403){requestId=null;sessionStorage.removeItem('moa-invite-request')}busy(false);return}currentJob=v.job_id;sessionStorage.setItem('moa-invite-job',currentJob);document.querySelector('#password').value='';await poll(currentJob)}catch(e){status.textContent='응답을 확인하지 못했습니다. 같은 버튼을 다시 누르면 중복 생성 없이 확인합니다.';busy(false)}}
form.onsubmit=e=>{e.preventDefault();submit()};document.querySelector('#copy').onclick=async()=>{const text='키움 자동매매 가입 안내\\n가입 주소: '+document.querySelector('#signup').href+'\\n초대 코드: '+document.querySelector('#invite-code').textContent+'\\n'+document.querySelector('#expires').textContent;try{await navigator.clipboard.writeText(text);status.textContent='초대 안내를 복사했습니다.'}catch(e){status.textContent='복사하지 못했습니다. 가입 주소와 초대 코드를 직접 복사해 주세요.'}};list();if(currentJob)poll(currentJob);
</script></body></html>'''


def settings_script():
    return '''<script id="user-management-settings">(()=>{
const settings=document.querySelector('#panel-settings'),tabs=document.querySelector('#settings-subtabs'),historyTab=document.querySelector('#settings-history-tab');
if(!settings||!tabs||!historyTab||settings.querySelector('#settings-user-management'))return;
const userTab=historyTab.cloneNode(false);userTab.id='settings-users-tab';userTab.textContent='사용자 관리';userTab.setAttribute('aria-controls','settings-users-panel');userTab.setAttribute('aria-selected','false');userTab.tabIndex=-1;historyTab.after(userTab);
const userPanel=document.createElement('div');userPanel.id='settings-users-panel';userPanel.setAttribute('role','tabpanel');userPanel.setAttribute('aria-labelledby','settings-users-tab');userPanel.hidden=true;
const card=document.createElement('section');card.id='settings-user-management';card.style.cssText='margin:20px 0;padding:18px;border:1px solid #dbe3e9;border-radius:16px;background:#fff;color:#344256;font-size:13px;line-height:1.7;box-sizing:border-box';
card.innerHTML='<strong style="font-size:16px">사용자 관리</strong><p style="margin:8px 0 14px;color:#66758a">새 사용자를 초대하고 가입 상태를 확인합니다. 계좌 연결 환경은 자동으로 준비됩니다.</p><a href="/admin/users" style="display:inline-block;padding:10px 16px;border-radius:10px;background:#147a67;color:#fff;text-decoration:none;font-weight:700">사용자 초대 · 관리 열기</a>';userPanel.append(card);settings.append(userPanel);
const allTabs=[...tabs.querySelectorAll('[role=tab]')];for(const tab of allTabs){tab.style.minWidth='0';tab.style.whiteSpace='nowrap';tab.style.fontSize='clamp(12px,3vw,14px)';tab.style.padding='8px 4px';}
const deselectUser=()=>{userPanel.hidden=true;userTab.setAttribute('aria-selected','false');userTab.tabIndex=-1;userTab.style.background='transparent';userTab.style.borderColor='transparent';userTab.style.color='#52657a';};
for(const tab of allTabs){if(tab!==userTab)tab.addEventListener('click',deselectUser);}
userTab.addEventListener('click',()=>{for(const tab of allTabs){const active=tab===userTab;const panel=document.getElementById(tab.getAttribute('aria-controls'));if(panel)panel.hidden=!active;tab.setAttribute('aria-selected',String(active));tab.tabIndex=active?0:-1;tab.style.background=active?'#fff':'transparent';tab.style.borderColor=active?'#d4e1e7':'transparent';tab.style.color=active?'#174f43':'#52657a';}});
tabs.addEventListener('keydown',e=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;const i=allTabs.indexOf(e.target);if(i<0)return;e.preventDefault();e.stopImmediatePropagation();const next=e.key==='Home'?0:e.key==='End'?allTabs.length-1:(i+(e.key==='ArrowRight'?1:-1)+allTabs.length)%allTabs.length;allTabs[next].click();allTabs[next].focus();},true);
if(location.hash==='#settings')document.querySelector('#tab-settings')?.click();
})();</script>'''
