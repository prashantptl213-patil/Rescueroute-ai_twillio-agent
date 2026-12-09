import os
import httpx
from twilio.rest import Client
from .store import PROVIDERS
SCHEMAS=[('set_safety','Record caller safety answer',{'safe':{'type':'BOOLEAN'}},['safe']),('quote','Find simulated service for confirmed location in Springfield Illinois',{'service':{'type':'STRING','enum':['battery','towing','tyre','fuel']},'location':{'type':'STRING'}},['service','location']),('book','Book the current demo quote after caller explicitly agrees',{'confirmed':{'type':'BOOLEAN'}},['confirmed']),('status','Get booking for current call',{},[]),('notify','Send demo booking SMS only after caller consents',{'consent':{'type':'BOOLEAN'}},['consent'])]
DECLARATIONS=[dict(name=n,description=d,parameters=dict(type='OBJECT',properties=p,required=r)) for n,d,p,r in SCHEMAS]
class Workflow:
    def __init__(self,store,call_id): self.store=store; self.call_id=call_id; self.safe=False; self.quote=None; self.approved=False; self.phone=''
    def persist(self):
        self.store.session(self.call_id,dict(safe=self.safe,quote=self.quote,approved=self.approved))
    def execute(self,name,args):
        if name=='set_safety':
            self.safe=args.get('safe') is True
            if not self.safe: self.quote=None; self.approved=False
            return {'safe':self.safe,'instruction':'If unsafe, contact local emergency services; this demo cannot dispatch emergency help.'}
        if name=='quote':
            self.quote=None; self.approved=False
            if not self.safe: return {'error':'Safety confirmation required'}
            loc=str(args.get('location','')).strip()
            if 'springfield' not in loc.lower() or 'illinois' not in loc.lower(): return {'error':'Demo coverage is Springfield, Illinois only; confirm full location'}
            if len(loc)>250: return {'error':'Location too long'}
            matches=[p for p in PROVIDERS if args.get('service') in p['services']]
            if not matches: return {'error':'No demo provider available'}
            p=min(matches,key=lambda p:p['eta'])
            try:
                response=httpx.get(os.getenv('GEOCODER_URL','https://nominatim.openstreetmap.org/search'),params={'q':loc,'format':'jsonv2','limit':1},headers={'User-Agent':os.getenv('GEOCODER_USER_AGENT','RescueRouteHackathon/1.0')},timeout=5); response.raise_for_status(); rows=response.json()
                if not rows: return {'error':'Location not found; ask for a more precise address'}
                lat,lon=float(rows[0]['lat']),float(rows[0]['lon'])
                if not (39.65<lat<39.95 and -89.85<lon<-89.45): return {'error':'Outside demo coverage'}
            except Exception: return {'error':'Geocoding unavailable; try again later'}
            self.quote=dict(provider=p['name'],service=args['service'],location=loc,price_usd=p['price'],eta_minutes=p['eta'],demo=True,lat=lat,lon=lon)
            return self.quote
        if name=='book':
            if not (self.safe and self.quote and self.approved and args.get('confirmed') is True): return {'error':'Caller must press 1 after hearing quote to confirm demo booking'}
            return self.store.book(self.call_id,self.quote)
        if name=='notify':
            booking=self.store.status(self.call_id)
            if 'error' in booking or args.get('consent') is not True: return {'error':'Booking and SMS consent required'}
            if os.getenv('ENABLE_SMS','false').lower()!='true': return {'status':'SMS disabled'}
            if not self.phone.startswith('+'): return {'error':'No usable caller number'}
            key='sms:'+self.call_id
            if not self.store.redis.set(key,'pending',nx=True,ex=86400): return {'status':'Already attempted'}
            try:
                m=Client(os.environ['TWILIO_ACCOUNT_SID'],os.environ['TWILIO_AUTH_TOKEN']).messages.create(to=self.phone,from_=os.environ['TWILIO_PHONE_NUMBER'],body='Demo booking '+booking['booking_id']+'. No actual vehicle dispatched.')
                return {'status':'submitted','sid':m.sid}
            except Exception: return {'error':'SMS submission failed or uncertain'}
        if name=='status': return self.store.status(self.call_id)
        return {'error':'Unknown tool'}
