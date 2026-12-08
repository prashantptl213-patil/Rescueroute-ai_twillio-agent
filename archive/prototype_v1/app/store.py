import os, uuid, json
import psycopg
from psycopg.types.json import Jsonb
import redis
PROVIDERS=[dict(id='P1',name='Demo Rapid Rescue',services=['battery','towing'],price=45,eta=18,lat=39.79,lon=-89.65),dict(id='P2',name='Demo Road Help',services=['towing','tyre','fuel'],price=60,eta=25,lat=39.77,lon=-89.63)]
class Store:
    def __init__(self,url):
        self.url=url
        self.redis=redis.Redis.from_url(os.getenv('REDIS_URL','redis://localhost:6379/0'),decode_responses=True)
    def connect(self): return psycopg.connect(self.url)
    def init(self):
        with self.connect() as c:
            c.execute('CREATE TABLE IF NOT EXISTS bookings (id TEXT PRIMARY KEY, call_id TEXT UNIQUE, data JSONB NOT NULL)')
        self.redis.ping()
    def book(self,call_id,quote):
        data=dict(quote,booking_id='RR-'+uuid.uuid4().hex[:8],status='demo_confirmed')
        with self.connect() as c:
            c.execute('INSERT INTO bookings VALUES (%s,%s,%s) ON CONFLICT (call_id) DO NOTHING',(data['booking_id'],call_id,Jsonb(data)))
            return c.execute('SELECT data FROM bookings WHERE call_id=%s',(call_id,)).fetchone()[0]
    def list(self):
        with self.connect() as c: return [r[0] for r in c.execute('SELECT data FROM bookings')]
    def status(self,call_id):
        with self.connect() as c:
            r=c.execute('SELECT data FROM bookings WHERE call_id=%s',(call_id,)).fetchone()
            return r[0] if r else {'error':'No booking for this call'}
    def session(self,call_id,state):
        self.redis.setex('call:'+call_id,3600,json.dumps(state))
