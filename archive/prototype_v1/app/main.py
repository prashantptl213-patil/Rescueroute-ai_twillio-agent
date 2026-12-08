import asyncio, base64, os, logging, secrets
from contextlib import suppress
from dotenv import load_dotenv
load_dotenv()
from fastapi import FastAPI, Request, WebSocket, HTTPException
from fastapi.responses import Response, HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import VoiceResponse, Connect, Stream, Parameter
from google import genai
from google.genai import types
from .audio import Codec
from .store import Store
from .tools import Workflow, DECLARATIONS
app=FastAPI(); log=logging.getLogger('rescue'); store=Store(os.getenv('DATABASE_URL','postgresql://rescue:rescue@localhost:5432/rescue'))
app.add_middleware(CORSMiddleware,allow_origins=[os.getenv('FRONTEND_ORIGIN','http://localhost:3000')],allow_methods=['GET'],allow_headers=['Authorization'])
@app.on_event('startup')
def startup(): store.init()
PHASE=int(os.getenv('PHASE','4'))
BASE=os.getenv('PUBLIC_BASE_URL','').rstrip('/')
TOKEN=os.getenv('TWILIO_AUTH_TOKEN','')
PROMPT='You are RescueRoute, an AI demo, not real roadside or emergency dispatch. Speak briefly. Ask if caller is safe, then ask service and exact location. Demo only covers Springfield Illinois. Never invent prices or availability. Use tools when enabled. If unsafe tell caller to contact local emergency services. Before booking read quote and ask caller to press 1 to approve; only then call book. Never claim real dispatch. If tools unavailable just converse and explain demo limits.'
def valid(url,params,sig): return bool(TOKEN and RequestValidator(TOKEN).validate(url,params,sig or ''))
@app.get('/health')
def health(): return {'ok':True,'phase':PHASE}
@app.post('/voice/incoming')
async def incoming(request:Request):
    form=await request.form()
    if not valid(BASE+'/voice/incoming',dict(form),request.headers.get('x-twilio-signature')): raise HTTPException(403)
    r=VoiceResponse(); r.say('Welcome to RescueRoute, a simulated AI roadside assistance service. No actual help will be dispatched.')
    if PHASE==1: r.say('Twilio connection successful.'); r.hangup()
    else:
        c=Connect(); stream=Stream(url=BASE.replace('https://','wss://',1)+'/ws/media'); stream.append(Parameter(name='caller',value=str(form.get('From','')))); c.append(stream); r.append(c); r.say('The AI session has ended. If you are in danger contact local emergency services.')
    return Response(str(r),media_type='application/xml')
@app.websocket('/ws/media')
async def media(ws:WebSocket):
    url=BASE.replace('https://','wss://',1)+'/ws/media'
    if not valid(url,{},ws.headers.get('x-twilio-signature')): await ws.close(code=1008); return
    await ws.accept(); codec=Codec(); tasks=[]
    try:
        while True:
            msg=await asyncio.wait_for(ws.receive_json(),10)
            if msg['event']=='start': break
        sid=msg['start']['streamSid']; call=msg['start']['callSid']; flow=Workflow(store,call); flow.phone=msg['start'].get('customParameters',{}).get('caller',''); await asyncio.to_thread(store.session,call,{'stage':'connected'})
        client=genai.Client(api_key=os.environ['GOOGLE_API_KEY'],http_options={'api_version':'v1beta'})
        config=dict(response_modalities=['AUDIO'],system_instruction=PROMPT,input_audio_transcription={},output_audio_transcription={})
        if PHASE>=4: config['tools']=[{'function_declarations':DECLARATIONS}]
        async with client.aio.live.connect(model=os.environ['GEMINI_LIVE_MODEL'],config=config) as session:
            lock=asyncio.Lock()
            async def send(**kwargs):
                async with lock: await session.send_realtime_input(**kwargs)
            async def inbound():
                while True:
                    m=await ws.receive_json(); event=m['event']
                    if event=='stop': return
                    if event=='media': await send(audio=types.Blob(data=codec.inbound(base64.b64decode(m['media']['payload'])),mime_type='audio/pcm;rate=16000'))
                    if event=='dtmf' and m['dtmf']['digit']=='1' and flow.quote and flow.safe:
                        flow.approved=True; await asyncio.to_thread(flow.persist)
                        await send(text='Caller pressed 1 to approve current demo quote. Proceed with booking.')
            async def outbound():
                while True:
                    async for m in session.receive():
                        c=m.server_content
                        if c:
                            if c.interrupted and PHASE>=3:
                                codec.out_state=None
                                await ws.send_json({'event':'clear','streamSid':sid})
                            elif c.model_turn:
                                for p in c.model_turn.parts or []:
                                    if p.inline_data and p.inline_data.data and (p.inline_data.mime_type or '').startswith('audio/'):
                                        payload=base64.b64encode(codec.outbound(p.inline_data.data)).decode()
                                        await ws.send_json({'event':'media','streamSid':sid,'media':{'payload':payload}})
                        if m.tool_call:
                            results=[]
                            for fc in m.tool_call.function_calls:
                                try: result=await asyncio.to_thread(flow.execute,fc.name,dict(fc.args or {})); await asyncio.to_thread(flow.persist)
                                except Exception: result={'error':'Tool failed; do not claim success'}
                                results.append(types.FunctionResponse(id=fc.id,name=fc.name,response={'result':result}))
                            async with lock: await session.send_tool_response(function_responses=results)
            await send(text='Greet caller briefly and ask whether they are safe.')
            tasks=[asyncio.create_task(inbound()),asyncio.create_task(outbound())]
            done,pending=await asyncio.wait(tasks,timeout=600,return_when=asyncio.FIRST_COMPLETED)
            for t in done: t.result()
    except Exception as e: log.warning('Call ended: %s',type(e).__name__)
    finally:
        for t in tasks: t.cancel()
        if tasks: await asyncio.gather(*tasks,return_exceptions=True)
        with suppress(Exception): await ws.close()
@app.get('/api/bookings')
def bookings(request:Request):
    token=os.getenv('DASHBOARD_TOKEN','')
    if not token or not secrets.compare_digest(request.headers.get('authorization',''),'Bearer '+token): raise HTTPException(401)
    return store.list()
@app.get('/api/providers')
def providers(request:Request):
    token=os.getenv('DASHBOARD_TOKEN','')
    if not token or not secrets.compare_digest(request.headers.get('authorization',''),'Bearer '+token): raise HTTPException(401)
    from .store import PROVIDERS
    return PROVIDERS
@app.get('/',response_class=HTMLResponse)
def dashboard():
    return '''<!doctype html><meta charset=utf-8><title>RescueRoute</title><style>body{font:16px system-ui;background:#eef2f6;color:#172b40;max-width:1000px;margin:60px auto;padding:20px}section{background:white;padding:24px;border-radius:14px}button,input{padding:12px}pre{white-space:pre-wrap}</style><h1>RescueRoute | Dispatch console</h1><p>Simulation only — no actual dispatch</p><section><input id="token" type="password" placeholder="Dashboard token"><button onclick="refresh()">Load bookings</button><pre id="out"></pre></section><script>async function refresh(){let r=await fetch('/api/bookings',{headers:{Authorization:'Bearer '+document.getElementById('token').value}});document.getElementById('out').textContent=JSON.stringify(await r.json(),null,2)}</script>'''
