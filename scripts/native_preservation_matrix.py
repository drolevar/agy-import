#!/usr/bin/env python3
"""Diagnostic phase-attributed native/helper preservation capture for one exact AGY binary.

This harness records measurements; scripts/native_certification.py is the
self-enforcing preservation regression gate.
"""
import json, os, shutil, sqlite3, subprocess, sys, threading, hashlib, tempfile, textwrap
from http.server import ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent))
import native_certification as nc

def digest(path):
    p=Path(path)
    return nc.sha256(p) if p.exists() and p.is_file() else None

def read_varint(data,at):
    value=0; shift=0
    while at<len(data):
        b=data[at]; at+=1; value |= (b&0x7f)<<shift
        if not b&0x80: return value,at
        shift+=7
    raise ValueError('truncated varint')

def parse_wire(data,depth=0):
    out=[]; at=0
    while at<len(data):
        key,at=read_varint(data,at); number=key>>3; wire=key&7
        item={'field':number,'wire':wire}
        if wire==0:
            value,at=read_varint(data,at); item['varint']=value
        elif wire==1:
            item['hex']=data[at:at+8].hex(); at+=8
        elif wire==2:
            length,at=read_varint(data,at); raw=data[at:at+length]; at+=length
            item['len']=length; item['hex']=raw.hex()
            try:
                text=raw.decode('utf-8')
                if all(ch=='\n' or ch=='\t' or ord(ch)>=32 for ch in text): item['text']=text
            except Exception: pass
            if depth<2:
                try: item['nested']=parse_wire(raw,depth+1)
                except Exception: pass
        elif wire==5:
            item['hex']=data[at:at+4].hex(); at+=4
        else:
            raise ValueError(f'unsupported wire type {wire}')
        out.append(item)
    return out

def decode_summary_row(row):
    if not row: return None
    result=dict(row)
    raw=result.pop('raw_summary',None)
    if raw is not None:
        result['raw_summary_len']=len(raw)
        result['raw_summary_sha256']=hashlib.sha256(raw).hexdigest()
        try: result['raw_summary_wire']=parse_wire(raw)
        except Exception as e: result['raw_summary_parse_error']=str(e)
    return result

def jetbox_evidence(path):
    p=Path(path)
    if not p.exists(): return {'exists':False}
    data=p.read_bytes()
    result={'exists':True,'sha256':hashlib.sha256(data).hexdigest(),'len':len(data)}
    try:
        fields=parse_wire(data)
        result['top_fields']=[{k:v for k,v in f.items() if k not in {'hex','nested'}} for f in fields]
        entries=[]
        for f in fields:
            if f.get('field')==1 and f.get('wire')==2:
                raw=bytes.fromhex(f['hex'])
                entry={'len':len(raw)}
                try: entry['wire']=parse_wire(raw)
                except Exception as e: entry['parse_error']=str(e)
                entries.append(entry)
        result['entries']=entries
    except Exception as e: result['parse_error']=str(e)
    return result

def sqlite_rows(path,query,args=()):
    if not Path(path).exists(): return []
    db=sqlite3.connect(path); db.row_factory=sqlite3.Row
    rows=[dict(r) for r in db.execute(query,args)]
    db.close(); return rows

CLIENT_GO=r'''
package main
import (
  "context"
  "encoding/json"
  "fmt"
  "os"
  client "github.com/drolevar/agy-import/client"
)
type input struct {OperationID, Workspace, Title string; Messages []client.Message}
func main(){
  var in input
  if err:=json.NewDecoder(os.Stdin).Decode(&in); err!=nil { panic(err) }
  c:=client.New(client.Options{Executable:os.Args[1],Store:os.Args[2]})
  result,err:=c.Import(context.Background(),client.Request{OperationID:in.OperationID,Workspace:in.Workspace,Title:in.Title,Source:client.Source{Application:"showagent",Provider:"codex",ConversationID:in.OperationID,Workspace:in.Workspace,Selection:"all"},Messages:in.Messages})
  out:=map[string]any{"result":result}
  if err!=nil { out["error"]=err.Error() }
  data,_:=json.Marshal(out); fmt.Println(string(data))
  if err!=nil { os.Exit(1) }
}
'''

def build_client_runner(root,repo):
    mod=root/'client-runner'; mod.mkdir()
    (mod/'main.go').write_text(CLIENT_GO)
    (mod/'go.mod').write_text('module matrixclient\n\ngo 1.22.0\n\nrequire github.com/drolevar/agy-import/client v0.0.0\nreplace github.com/drolevar/agy-import/client => '+str(repo/'client')+'\n')
    cp=subprocess.run(['go','build','-o',str(root/'client-import'),'.'],cwd=mod,capture_output=True,text=True)
    if cp.returncode: raise RuntimeError('client runner build failed: '+cp.stderr)
    return root/'client-import'

def client_import(runner,helper,store,request):
    cp=subprocess.run([str(runner),str(helper),str(store)],input=json.dumps(request),capture_output=True,text=True)
    try: payload=json.loads(cp.stdout.strip().splitlines()[-1]) if cp.stdout.strip() else {}
    except Exception: payload={'parse_error':cp.stdout}
    return {'returncode':cp.returncode,'payload':payload,'stderr':cp.stderr}

def main():
    if len(sys.argv)!=5:
        print('usage: native_preservation_matrix.py HELPER AGY_BINARY OUTDIR REPO_ROOT'); return 2
    helper,agy,outdir,repo=map(Path,sys.argv[1:5]); repo=repo.resolve()
    root=outdir.resolve(); shutil.rmtree(root,ignore_errors=True); root.mkdir(parents=True)
    server=ThreadingHTTPServer(('127.0.0.1',0),nc.Handler); threading.Thread(target=server.serve_forever,daemon=True).start()
    proxy=ThreadingHTTPServer(('127.0.0.1',0),nc.DenyProxyHandler); threading.Thread(target=proxy.serve_forever,daemon=True).start()
    port=server.server_address[1]; proxy_url=f'http://127.0.0.1:{proxy.server_address[1]}'
    base_env={'XDG_CONFIG_HOME':str(root/'xdg-config'),'XDG_CACHE_HOME':str(root/'xdg-cache'),'PATH':os.environ.get('PATH',''),'LANG':'C.UTF-8','LC_ALL':'C.UTF-8','TERM':'dumb','NO_COLOR':'1','AGY_CLI_DISABLE_AUTO_UPDATE':'1','AGY_CLI_HIDE_ACCOUNT_INFO':'1','GEMINI_API_KEY':'offline-key','GOOGLE_GEMINI_BASE_URL':f'http://127.0.0.1:{port}','HTTP_PROXY':proxy_url,'HTTPS_PROXY':proxy_url,'http_proxy':proxy_url,'https_proxy':proxy_url,'NO_PROXY':'127.0.0.1,localhost','no_proxy':'127.0.0.1,localhost'}
    try: runner=build_client_runner(root,repo)
    except Exception as e:
        print(json.dumps({'status':'failed','failure':str(e)})); return 1
    seed_messages=[{'role':'user','text':'MATRIX_SEED_USER exact history\nwith newline'},{'role':'assistant','text':'MATRIX_SEED_ASSISTANT exact reply'}]
    target_messages=[{'role':'user','text':'MATRIX_TARGET_USER exact history'},{'role':'assistant','text':'MATRIX_TARGET_ASSISTANT exact reply'}]
    report={'status':'diagnostic_capture','agy_sha256':nc.sha256(agy),'helper_sha256':nc.sha256(helper),'cases':{}}

    def make_case(seed_origin,target_origin):
        name=f'{seed_origin}-seed_{target_origin}-target'; case_root=root/name
        home=case_root/'home'; store=home/'.gemini'/'antigravity-cli'; work=case_root/'work'
        store.mkdir(parents=True); work.mkdir(parents=True)
        (store/'settings.json').write_text(json.dumps({'modelProvider':'gemini','matrixSentinel':'SETTINGS_SENTINEL'})+'\n')
        env=dict(base_env,HOME=str(home))
        case={'seed_origin':seed_origin,'target_origin':target_origin,'phases':{},'paths':{'store':str(store),'work':str(work)}}
        def native(prompt,conv=None,timeout=80):
            cmd=[str(agy),'--add-dir',str(work),'--mode','plan','--effort','low','--dangerously-skip-permissions','--disable-slash-commands','--print-timeout=45s','--output-format','json']
            if conv: cmd += ['--conversation',conv]
            cmd += ['--print',prompt]
            cp=nc.run(cmd,env,work,timeout=timeout)
            payload={}
            try: payload=json.loads(cp.stdout)
            except Exception: pass
            return {'returncode':cp.returncode,'stdout':cp.stdout,'stderr':cp.stderr,'json':payload}
        def req_for(prefix,messages,workspace):
            return {'OperationID':prefix+'-'+name,'Workspace':str(workspace),'Title':prefix+' conversation','Messages':messages}
        def import_conv(prefix,messages):
            request=req_for(prefix,messages,work)
            return request,client_import(runner,helper,store,request)
        def capture(phase):
            dbfile=store/'conversation_summaries.db'
            rows=sqlite_rows(dbfile,'select * from conversation_summaries')
            seed_id=case.get('seed_id')
            row=next((r for r in rows if r.get('conversation_id')==seed_id),None)
            seed_db=store/'conversations'/(seed_id+'.db') if seed_id else case_root/'missing.db'
            transcript=store/'brain'/seed_id/'.system_generated'/'logs'/'transcript_full.jsonl' if seed_id else case_root/'missing.transcript'
            listing=nc.run([str(agy),'conversations','list','--limit','0'],env,work,timeout=30)
            evidence={'summary_row':decode_summary_row(row),'database_sha256':digest(seed_db),'transcript_sha256':digest(transcript),'jetbox':jetbox_evidence(store/'jetbox_summaries_proto.pb'),'settings':json.loads((store/'settings.json').read_text()) if (store/'settings.json').exists() else None,'listing':{'returncode':listing.returncode,'stdout':listing.stdout,'stderr':listing.stderr,'seed_visible':bool(seed_id and seed_id in listing.stdout)}}
            case['phases'][phase]=evidence
        # seed creation
        if seed_origin=='native':
            created=native('MATRIX_SEED_USER exact history\nwith newline')
            case['seed_creation']=created
            case['seed_id']=created['json'].get('conversation_id')
        else:
            request,result=import_conv('matrix-seed',seed_messages)
            case['seed_import']=result; case['seed_request']=request
            case['seed_id']=result['payload'].get('result',{}).get('conversation_id')
        capture('after_seed_creation')
        # target creation/import
        if target_origin=='native':
            created=native('MATRIX_TARGET_USER exact history')
            case['target_creation']=created
            case['target_id']=created['json'].get('conversation_id')
        else:
            request,result=import_conv('matrix-target',target_messages)
            case['target_import']=result; case['target_request']=request
            case['target_id']=result['payload'].get('result',{}).get('conversation_id')
        capture('after_target_creation_or_import')
        case['first_continuation']=native('MATRIX_TARGET_FIRST_CONTINUATION',case.get('target_id'))
        capture('after_first_continuation')
        case['reopen']=native('MATRIX_TARGET_REOPEN',case.get('target_id'))
        capture('after_reopen')
        # Exact retry through the real independent client for helper-created seed/target.
        retries={}
        if seed_origin=='helper': retries['seed']=client_import(runner,helper,store,case['seed_request'])
        if target_origin=='helper': retries['target']=client_import(runner,helper,store,case['target_request'])
        case['client_exact_retries']=retries
        capture('after_helper_retry')
        # Native supported CLI listing is checked in every capture. Now test actual reopening of the unopened seed.
        case['seed_reopen']=native('MATRIX_SEED_REOPEN',case.get('seed_id'))
        capture('after_seed_reopen_practical_check')
        case['practical']={'listing_visible_before_seed_reopen':case['phases']['after_helper_retry']['listing']['seed_visible'],'seed_reopen_returncode':case['seed_reopen']['returncode'],'seed_reopen_response':case['seed_reopen']['json'].get('response')}
        if seed_origin=='helper':
            retry=retries.get('seed',{}).get('payload',{}).get('result',{})
            case['practical']['client_retry_status']=retry.get('status')
            case['practical']['client_retry_stable_identity']=retry.get('conversation_id')==case.get('seed_id')
        return name,case

    for seed_origin in ('native','helper'):
        for target_origin in ('native','helper'):
            name,case=make_case(seed_origin,target_origin)
            report['cases'][name]=case
    server.shutdown(); server.server_close(); proxy.shutdown(); proxy.server_close()
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0
if __name__=='__main__': sys.exit(main())
