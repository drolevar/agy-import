#!/usr/bin/env python3
"""Controlled-provider native certification for one exact AGY linux/x64 binary."""
import json, os, shutil, subprocess, sys, threading, hashlib, sqlite3, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

requests=[]
class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*args): pass
    def readbody(self):
        if self.headers.get('transfer-encoding','').lower()=='chunked':
            out=b''
            while True:
                line=self.rfile.readline().strip()
                if not line: continue
                n=int(line,16)
                if n==0:
                    self.rfile.readline(); break
                out+=self.rfile.read(n); self.rfile.read(2)
            return out
        return self.rfile.read(int(self.headers.get('content-length','0')))
    def send_body(self, body, ctype='application/json'):
        data=body.encode() if isinstance(body,str) else body
        self.send_response(200); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        if self.path.rstrip('/') in {'/v1beta/models','/v1/models','/models'}:
            self.send_body(json.dumps({'models':[{'name':'models/gemini-3.1-pro-preview','displayName':'offline','supportedGenerationMethods':['generateContent','streamGenerateContent']}]}))
        else: self.send_error(404)
    def do_POST(self):
        raw=self.readbody()
        try: payload=json.loads(raw)
        except Exception: self.send_error(400); return
        requests.append((self.path,payload))
        response={'candidates':[{'content':{'role':'model','parts':[{'text':'NATIVE_CERTIFICATION_REPLY'}]},'finishReason':'STOP','index':0}], 'usageMetadata':{'promptTokenCount':1,'candidatesTokenCount':1,'totalTokenCount':2}, 'modelVersion':'offline-certification','responseId':'offline'}
        if ':streamGenerateContent' in self.path: self.send_body('data: '+json.dumps(response)+'\n\n','text/event-stream')
        elif ':generateContent' in self.path: self.send_body(json.dumps(response))
        else: self.send_error(404)


proxy_requests=[]
class DenyProxyHandler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*args): pass
    def deny(self, target):
        proxy_requests.append(target)
        self.send_error(403,'Outbound network access is denied by the certification proxy')
    def do_CONNECT(self): self.deny(self.path)
    def do_GET(self): self.deny(self.path)
    def do_POST(self): self.deny(self.path)
    def do_PUT(self): self.deny(self.path)
    def do_DELETE(self): self.deny(self.path)
    def do_HEAD(self): self.deny(self.path)

def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for chunk in iter(lambda:f.read(1<<20),b''): h.update(chunk)
    return h.hexdigest()

def fail(message, evidence):
    print(json.dumps({'status':'failed','failure':message,'evidence':evidence},indent=2,sort_keys=True))
    sys.exit(1)

def run(cmd,env,cwd,timeout=60,input_data=None):
    return subprocess.run(cmd,cwd=cwd,env=env,input=input_data,capture_output=True,text=True,timeout=timeout)

def snapshot(root):
    return {str(p.relative_to(root)):sha256(p) for p in root.rglob('*') if p.is_file()}

def jsonl(path):
    rows=[]
    for line in Path(path).read_text().splitlines():
        if line.strip(): rows.append(json.loads(line))
    return rows

def main():
    if len(sys.argv) not in (4,5):
        print('usage: native_certification.py HELPER AGY_BINARY OUTDIR [SHOWAGENT]'); return 2
    helper,agy,outdir=map(Path,sys.argv[1:4]); showagent=Path(sys.argv[4]) if len(sys.argv)==5 else None
    root=outdir.resolve(); shutil.rmtree(root,ignore_errors=True)
    home=root/'home'; store=home/'.gemini'/'antigravity-cli'; work=root/'work'
    store.mkdir(parents=True); work.mkdir(parents=True)
    (store/'settings.json').write_text(json.dumps({'modelProvider':'gemini'})+'\n')
    (work/'preexisting.txt').write_text('do not modify\n')

    server=ThreadingHTTPServer(('127.0.0.1',0),Handler); threading.Thread(target=server.serve_forever,daemon=True).start()
    proxy=ThreadingHTTPServer(('127.0.0.1',0),DenyProxyHandler); threading.Thread(target=proxy.serve_forever,daemon=True).start()
    port=server.server_address[1]; proxy_port=proxy.server_address[1]; proxy_url=f'http://127.0.0.1:{proxy_port}'
    env={'HOME':str(home),'XDG_CONFIG_HOME':str(root/'xdg-config'),'XDG_CACHE_HOME':str(root/'xdg-cache'),'PATH':os.environ.get('PATH',''),'LANG':'C.UTF-8','LC_ALL':'C.UTF-8','TERM':'dumb','NO_COLOR':'1','AGY_CLI_DISABLE_AUTO_UPDATE':'1','AGY_CLI_HIDE_ACCOUNT_INFO':'1','GEMINI_API_KEY':'offline-key','GOOGLE_GEMINI_BASE_URL':f'http://127.0.0.1:{port}','HTTP_PROXY':proxy_url,'HTTPS_PROXY':proxy_url,'http_proxy':proxy_url,'https_proxy':proxy_url,'NO_PROXY':'127.0.0.1,localhost','no_proxy':'127.0.0.1,localhost'}
    evidence={'platform':'linux/amd64','helper_sha256':sha256(helper),'agy_sha256':sha256(agy),'harness_revision':os.environ.get('GITHUB_SHA','local'),'run_url':os.environ.get('CERT_RUN_URL',''),'checks':{}}
    before=snapshot(work)
    request={'protocol':'agy-import','protocol_version':1,'operation_id':'native-certification-001','source':{'application':'showagent','provider':'codex','conversation_id':'native-certification-source','workspace':str(work),'selection':'all'},'target':{'workspace':str(work),'title':'Native certification import'},'history':{'representation':'user_assistant_text','truncated':False,'redacted':False,'messages':[{'role':'user','text':'NATIVE_CERT_ALPHA_MARKER please remember omega.\nExact newline and "quote".'},{'role':'assistant','text':'NATIVE_CERT_OMEGA_MARKER remembered.'}]}}
    reqfile=root/'request.json'; reqfile.write_text(json.dumps(request))
    cp=run([str(helper),'import','--input',str(reqfile),'--store',str(store),'--agy',str(agy),'--json'],env,work)
    evidence['import']={'returncode':cp.returncode,'stdout':cp.stdout,'stderr':cp.stderr,'provider_requests':len(requests),'project_files_unchanged':snapshot(work)==before}
    if cp.returncode or len(requests)!=0 or not evidence['import']['project_files_unchanged']:
        server.shutdown(); server.server_close(); fail('import failed, made a model request, or changed project files',evidence)
    imported=json.loads(cp.stdout); conv=imported['conversation_id']

    def native(prompt):
        cmd=[str(agy),'--add-dir',str(work),'--conversation',conv,'--mode','plan','--effort','low','--dangerously-skip-permissions','--disable-slash-commands','--print-timeout=45s','--output-format','json','--print',prompt]
        return run(cmd,env,work,timeout=80,input_data=None)
    try:
        first=native('NATIVE_CERT_FOLLOWUP_MARKER')
    except subprocess.TimeoutExpired as e:
        evidence['continuation_timeout']=str(e); server.shutdown(); server.server_close(); fail('first native continuation timed out',evidence)
    evidence['first_continuation']={'returncode':first.returncode,'stdout':first.stdout,'stderr':first.stderr,'provider_requests':len(requests),'project_files_unchanged':snapshot(work)==before}
    if first.returncode or len(requests)!=1:
        server.shutdown(); server.server_close(); fail('first continuation did not make exactly one controlled request',evidence)
    payload=requests[0][1]; text=json.dumps(payload)
    evidence['request']={'path':requests[0][0],'has_imported_user_marker':'NATIVE_CERT_ALPHA_MARKER' in text,'has_imported_assistant_marker':'NATIVE_CERT_OMEGA_MARKER' in text,'has_followup':'NATIVE_CERT_FOLLOWUP_MARKER' in text,'roles_in_order':text.find('NATIVE_CERT_ALPHA_MARKER') < text.find('NATIVE_CERT_OMEGA_MARKER') < text.find('NATIVE_CERT_FOLLOWUP_MARKER')}
    if not all(evidence['request'][k] for k in ('has_imported_user_marker','has_imported_assistant_marker','has_followup','roles_in_order')):
        server.shutdown(); server.server_close(); fail('controlled request did not carry exact history/follow-up markers in order',evidence)
    if 'NATIVE_CERTIFICATION_REPLY' not in first.stdout:
        server.shutdown(); server.server_close(); fail('deterministic provider reply was not returned by native continuation',evidence)

    # Prove persistence before opening a second process.
    transcripts=jsonl(imported['transcript_path'])
    evidence['persistence']={'transcript_reply_records':sum(1 for r in transcripts if r.get('type')=='PLANNER_RESPONSE' and r.get('content')=='NATIVE_CERTIFICATION_REPLY'),'conversation_id':conv}
    db=sqlite3.connect(f"file:{imported['database_path']}?mode=ro",uri=True)
    step_count=db.execute('select count(*) from steps').fetchone()[0]
    db.close()
    evidence['persistence']['step_count_after_first_continuation']=step_count
    if evidence['persistence']['transcript_reply_records'] < 1 or step_count < 4:
        server.shutdown(); server.server_close(); fail('controlled reply was not persisted in the original conversation',evidence)

    try:
        second=native('NATIVE_CERT_REOPEN_MARKER')
    except subprocess.TimeoutExpired as e:
        evidence['reopen_timeout']=str(e); server.shutdown(); server.server_close(); fail('reopen continuation timed out',evidence)
    evidence['second_continuation']={'returncode':second.returncode,'stdout':second.stdout,'stderr':second.stderr,'provider_requests':len(requests),'project_files_unchanged':snapshot(work)==before}
    if second.returncode or len(requests)!=2 or 'NATIVE_CERTIFICATION_REPLY' not in second.stdout:
        server.shutdown(); server.server_close(); fail('new native process did not reopen and continue the same conversation',evidence)
    second_text=json.dumps(requests[1][1])
    evidence['reopen_request']={'has_prior_followup':'NATIVE_CERT_FOLLOWUP_MARKER' in second_text,'has_reopen_followup':'NATIVE_CERT_REOPEN_MARKER' in second_text}
    if not all(evidence['reopen_request'].values()):
        server.shutdown(); server.server_close(); fail('reopened request did not include persisted prior and new turns',evidence)

    # Exact retry after continuation must preserve identity and not duplicate turns.
    db=sqlite3.connect(f"file:{imported['database_path']}?mode=ro",uri=True); before_steps=db.execute('select count(*) from steps').fetchone()[0]; db.close()
    retry=run([str(helper),'import','--input',str(reqfile),'--store',str(store),'--agy',str(agy),'--json'],env,work)
    retry_json=json.loads(retry.stdout) if retry.stdout.strip().startswith('{') else {}
    db=sqlite3.connect(f"file:{imported['database_path']}?mode=ro",uri=True); after_steps=db.execute('select count(*) from steps').fetchone()[0]; db.close()
    evidence['exact_retry_after_continuation']={'returncode':retry.returncode,'status':retry_json.get('status'),'stable_identity':retry_json.get('conversation_id')==conv,'step_count_before':before_steps,'step_count_after':after_steps}
    if retry.returncode or retry_json.get('status')!='already_exists' or retry_json.get('conversation_id')!=conv or before_steps!=after_steps:
        server.shutdown(); server.server_close(); fail('exact retry after continuation was unstable or duplicated turns',evidence)

    if showagent:
        discovery_env=dict(env)
        discovery_env.update({'ANTIGRAVITY_HOME':str(home/'.gemini'),'CODEX_HOME':str(root/'empty-codex'),'CLAUDE_HOME':str(root/'empty-claude'),'JCODE_HOME':str(root/'empty-jcode'),'OPENCODE_DATA_HOME':str(root/'empty-opencode'),'MIMOCODE_HOME':str(root/'empty-mimocode'),'GEMINI_CLI_HOME':str(root/'empty-gemini'),'PI_CODING_AGENT_DIR':str(root/'empty-pi'),'PI_CODING_AGENT_SESSION_DIR':''})
        disc=run([str(showagent),'list','--json'],discovery_env,work)
        rows=json.loads(disc.stdout) if disc.returncode==0 else []
        row=next((r for r in rows if r.get('id')==conv),None)
        evidence['discovery']={'returncode':disc.returncode,'row':row,'stderr':disc.stderr}
        if not row or row.get('provider')!='antigravity' or row.get('workspace')!=str(work):
            server.shutdown(); server.server_close(); fail('fresh showagent discovery did not find the resumable conversation identity/workspace',evidence)
    else:
        evidence['discovery']={'skipped':'showagent binary not supplied'}

    evidence['outbound_constraint']={'deny_proxy_targets':proxy_requests,'note':'localhost provider is excluded through NO_PROXY; all proxied non-local HTTP/HTTPS access is denied and recorded'}
    evidence['unrelated_preservation']={'settings_exists':(store/'settings.json').exists(),'project_files_unchanged':snapshot(work)==before}
    server.shutdown(); server.server_close(); proxy.shutdown(); proxy.server_close()
    if not all(evidence['unrelated_preservation'].values()): fail('unrelated store/project data was not preserved',evidence)
    evidence['checks']={'import_isolation':'passed','controlled_history_delivery':'passed','persistence':'passed','reopen':'passed','discovery':'passed' if showagent else 'not_run','exact_retry':'passed','unrelated_preservation':'passed'}
    print(json.dumps({'status':'passed','conversation_id':conv,'evidence':evidence},indent=2,sort_keys=True))
if __name__=='__main__': sys.exit(main())
