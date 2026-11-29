#!/usr/bin/env python3
"""Real-linux native certification rehearsal for one exact AGY binary.

The harness uses an isolated HOME, a deterministic localhost Gemini-compatible
provider, and synthetic marker conversations. It never calls model vendors
intentionally; a nonzero controlled-provider request count is required.
"""
import json, os, shutil, subprocess, sys, threading, hashlib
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
                n=int(self.rfile.readline().strip(),16)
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
        reply=os.environ.get('CERT_REPLY','NATIVE_CERTIFICATION_REPLY')
        response={'candidates':[{'content':{'role':'model','parts':[{'text':reply}]},'finishReason':'STOP','index':0}], 'usageMetadata':{'promptTokenCount':1,'candidatesTokenCount':1,'totalTokenCount':2}, 'modelVersion':'offline-certification','responseId':'offline'}
        if ':streamGenerateContent' in self.path: self.send_body('data: '+json.dumps(response)+'\n\n','text/event-stream')
        elif ':generateContent' in self.path: self.send_body(json.dumps(response))
        else: self.send_error(404)

def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for chunk in iter(lambda:f.read(1<<20),b''): h.update(chunk)
    return h.hexdigest()

def fail(message, evidence):
    print(json.dumps({'status':'failed','failure':message,'evidence':evidence},indent=2))
    sys.exit(1)

def main():
    if len(sys.argv)!=4:
        print('usage: native_certification.py HELPER AGY_BINARY OUTDIR'); return 2
    helper,agy,outdir=map(Path,sys.argv[1:])
    root=outdir.resolve(); shutil.rmtree(root,ignore_errors=True)
    home=root/'home'; store=home/'.gemini'/'antigravity-cli'; work=root/'work'
    store.mkdir(parents=True); work.mkdir(parents=True)
    (work/'preexisting.txt').write_text('do not modify\n')
    request={'protocol':'agy-import','protocol_version':1,'operation_id':'native-certification-001','source':{'application':'showagent','provider':'codex','conversation_id':'native-certification-source','workspace':str(work),'selection':'all'},'target':{'workspace':str(work),'title':'Native certification import'},'history':{'representation':'user_assistant_text','truncated':False,'redacted':False,'messages':[{'role':'user','text':'NATIVE_CERT_ALPHA_MARKER please remember omega.'},{'role':'assistant','text':'NATIVE_CERT_OMEGA_MARKER remembered.'}]}}
    reqfile=root/'request.json'; reqfile.write_text(json.dumps(request))
    cp=subprocess.run([str(helper),'import','--input',str(reqfile),'--store',str(store),'--agy',str(agy),'--json'],capture_output=True,text=True)
    evidence={'import_stdout':cp.stdout,'import_stderr':cp.stderr,'import_returncode':cp.returncode,'import_controlled_provider_requests':len(requests)}
    if cp.returncode or len(requests)!=0: fail('import failed or made a model request',evidence)
    imported=json.loads(cp.stdout); conv=imported['conversation_id']
    before={str(p.relative_to(work)):sha256(p) for p in work.rglob('*') if p.is_file()}
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler); threading.Thread(target=server.serve_forever,daemon=True).start()
    env={'HOME':str(home),'XDG_CONFIG_HOME':str(root/'xdg-config'),'XDG_CACHE_HOME':str(root/'xdg-cache'),'PATH':os.environ.get('PATH',''),'LANG':'C.UTF-8','LC_ALL':'C.UTF-8','TERM':'dumb','NO_COLOR':'1','AGY_CLI_DISABLE_AUTO_UPDATE':'1','AGY_CLI_HIDE_ACCOUNT_INFO':'1','GEMINI_API_KEY':'offline-key','GOOGLE_GEMINI_BASE_URL':f'http://127.0.0.1:{server.server_address[1]}','NO_PROXY':'127.0.0.1,localhost','no_proxy':'127.0.0.1,localhost'}
    cmd=[str(agy),'--add-dir',str(work),'--conversation',conv,'--mode','plan','--effort','low','--dangerously-skip-permissions','--disable-slash-commands','--print-timeout=45s','--output-format','json','--print','NATIVE_CERT_FOLLOWUP_MARKER']
    try:
        cp=subprocess.run(cmd,cwd=work,env=env,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=100)
    finally:
        server.shutdown(); server.server_close()
    evidence.update({'continuation_stdout':cp.stdout,'continuation_stderr':cp.stderr,'continuation_returncode':cp.returncode,'controlled_provider_requests':len(requests),'request_paths':[p for p,v in requests]})
    text=json.dumps([v for p,v in requests])
    evidence['history_alpha_present']= 'NATIVE_CERT_ALPHA_MARKER' in text
    evidence['followup_present']= 'NATIVE_CERT_FOLLOWUP_MARKER' in text
    evidence['reply_is_controlled']= 'NATIVE_CERTIFICATION_REPLY' in cp.stdout
    after={str(p.relative_to(work)):sha256(p) for p in work.rglob('*') if p.is_file()}
    evidence['project_files_unchanged']=before==after
    transcript=Path(imported['transcript_path'])
    evidence['transcript_exists']=transcript.exists()
    evidence['conversation_db_exists']=Path(imported['database_path']).exists()
    evidence['jetbox_exists']=(store/'jetbox_summaries_proto.pb').exists()
    if cp.returncode: fail('native continuation command failed',evidence)
    if len(requests)!=1: fail('continuation did not make exactly one controlled-provider request; redirection/authentication is not proven',evidence)
    if not all([evidence['history_alpha_present'],evidence['followup_present'],evidence['reply_is_controlled'],evidence['project_files_unchanged'],evidence['transcript_exists'],evidence['conversation_db_exists'],evidence['jetbox_exists']]): fail('one or more certification gates failed',evidence)
    print(json.dumps({'status':'passed','conversation_id':conv,'evidence':evidence},indent=2))
if __name__=='__main__': sys.exit(main())
