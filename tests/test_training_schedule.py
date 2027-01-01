"""Training sampling: exact cron/local-time and durable whole-group tests."""
from dataclasses import replace
from datetime import datetime, timezone
import time
import unittest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi.testclient import TestClient
from reader.app import create_app
from reader.learning_store import LearningStore
from reader.training_schedule import DEFAULT_CRON, next_training_time, training_slot, validate_cron, validate_timezone
from reader.reading_store import DiagnosticPair
from reader.scheduler_runtime import ClockSample, _Observation
from reader.operational_identity import V2_OPERATIONAL_POLICY
from test_reading_store import POLICY
import test_operational_provenance as fixture


def ms(value):
    return int(datetime.fromisoformat(value).timestamp()*1000)


class CronTests(unittest.TestCase):
    def test_numeric_cron_and_bounded_latest_window(self):
        def slot(local,cron=DEFAULT_CRON,zone='UTC',**kw):
            value=training_slot(cron,zone,ms(local),**kw)
            return datetime.fromtimestamp(value/1000,timezone.utc).isoformat() if value is not None else None
        self.assertIsNone(slot('2027-01-01T03:59:59+00:00'))
        self.assertEqual(slot('2027-01-01T04:00:00+00:00'),'2027-01-01T04:00:00+00:00')
        self.assertEqual(slot('2027-01-01T04:29:59+00:00'),'2027-01-01T04:00:00+00:00')
        self.assertEqual(slot('2027-01-01T04:31:00+00:00'),'2027-01-01T04:30:00+00:00')
        self.assertEqual(slot('2027-01-01T21:59:59+00:00'),'2027-01-01T21:30:00+00:00')
        self.assertIsNone(slot('2027-01-01T21:59:59+00:00',capture_times=(ms('2027-01-01T22:00:00+00:00'),)))
        self.assertIsNone(slot('2027-01-01T22:00:00+00:00'))
        self.assertIsNone(slot('2027-01-01T01:00:00+00:00'))
        self.assertEqual(slot('2027-01-01T04:16:00+00:00','0,15,45 4-21 * * 1-5'),'2027-01-01T04:15:00+00:00')
        self.assertIsNone(slot('2027-01-02T04:16:00+00:00','0,15,45 4-21 * * 1-5'))
        self.assertIsNone(slot('2027-01-01T04:31:00+00:00','0 4 * * *'))
        self.assertEqual(slot('2027-01-03T04:03:00+00:00','0 4 * * 7'),'2027-01-03T04:00:00+00:00')
        self.assertEqual(slot('2027-01-03T04:03:00+00:00','0 4 2 * 0'),'2027-01-03T04:00:00+00:00')
        self.assertEqual(validate_cron('  */30   4-21 * * *  '),DEFAULT_CRON)
        for invalid in (None,False,{},'', '1 2 3 4','0 24 * * *','60 4 * * *','*/0 4 * * *','0 21-4 * * *',
                        '0 4 32 * *','0 4 * 13 *','0 4 * * 8','0 4 * * MON','@hourly','0 4 * * *;echo','0 4 * * *\n','1/2 4 * * *','0,'*80+' 4 * * *'):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):validate_cron(invalid)
        for invalid in (None,False,'', '../etc/passwd','Europe//Vienna','Unknown/NotAZone','local\n','a'*80):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):validate_timezone(invalid)
        self.assertEqual(next_training_time(DEFAULT_CRON,'UTC',ms('2027-01-01T21:35:00+00:00')),'2027-01-02T04:00+00:00')
        self.assertEqual(next_training_time('0 4 29 2 *','UTC',ms('2027-03-01T04:00:00+00:00')),'2028-02-29T04:00+00:00')
        self.assertIsNone(next_training_time('0 4 31 2 *','UTC',ms('2027-03-01T04:00:00+00:00')))

    def test_iana_timezone_and_dst_gaps_and_folds(self):
        try:ZoneInfo('Europe/Vienna')
        except ZoneInfoNotFoundError:self.skipTest('Host has no IANA timezone database; Linux container test covers DST')
        def slot(time_,cron=DEFAULT_CRON):return training_slot(cron,'Europe/Vienna',ms(time_))
        self.assertEqual(slot('2027-01-01T03:12:00+00:00'),ms('2027-01-01T03:00:00+00:00'))
        self.assertIsNone(slot('2027-01-01T21:00:00+00:00'))
        self.assertEqual(slot('2027-07-01T02:12:00+00:00'),ms('2027-07-01T02:00:00+00:00'))
        self.assertIsNone(slot('2027-07-01T20:00:00+00:00'))
        self.assertEqual(next_training_time('30 2 * * *','Europe/Vienna',ms('2027-03-27T23:59:00+00:00')),'2027-03-29T02:30+02:00')
        first=slot('2027-10-31T00:31:00+00:00','30 2 * * *');second=slot('2027-10-31T01:31:00+00:00','30 2 * * *')
        self.assertNotEqual(first,second);self.assertEqual(second-first,3_600_000)
        self.assertEqual(next_training_time('30 2 * * *','Europe/Vienna',first),'2027-10-31T02:30+01:00')


class TrainingCollectionTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.OperationalStoreTests('runTest');self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.store=self.f.store;self.meter=fixture.METER;self.learning=LearningStore(self.store)
        self.path='/api/v1/meters/'+self.meter+'/learning'
        self.token=self.learning.configure(self.meter,0,True,DEFAULT_CRON,'UTC')['revision']

    def recorded_group(self,start):
        started=ms(start);config=self.store.get_configuration(self.meter)
        fence=self.f.readings.prepare(self.meter,config['revision'],config['operation']['frames_per_attempt'])
        images=self.f.burst(fence);actual=images[:-1]  # Failed capture stores actual prefix only.
        observations=tuple(_Observation(image,ClockSample(started+1000+i*1000,100+i,True),fence.first_sequence+i) for i,image in enumerate(actual))
        done=ClockSample(started+len(images)*1000,105,True)
        self.assertTrue(self.f.readings.record(fence,None,completed_at_ms=done.utc_ms,failed_reason='capture_timeout',
            lease_check=lambda:True,diagnostic=DiagnosticPair(actual[-1],fixture.JPEG)))
        return fence,config,observations,ClockSample(started,99,True),done

    def collect(self,row,token=None):
        fence,config,observations,started,done=row
        policy=replace(POLICY,frame_count=fence.last_sequence-fence.first_sequence+1,adapter_policy_id=V2_OPERATIONAL_POLICY.policy_id)
        return self.learning.collect_burst(fence,config,self.token if token is None else token,observations,
                started=started,completed=done,policy=policy,clock_qualified=None,deadline=time.monotonic()+3)

    def test_actual_transaction_one_group_per_slot_survives_delete_restart(self):
        night='2027-01-01T03:59:00+00:00';first='2027-01-01T04:03:00+00:00';second='2027-01-01T04:09:00+00:00'
        self.assertIsNone(self.learning.opt_in(self.meter,ms(night)))
        self.assertFalse(self.collect(self.recorded_group(night)))  # nonwaiting opt-in cannot be bypassed
        self.assertEqual(self.learning.opt_in(self.meter,ms(first)),self.token)
        row=self.recorded_group(first)
        from unittest.mock import patch
        with patch('reader.learning_store.MAX_TOTAL_BYTES',1):self.assertFalse(self.collect(row))
        self.assertEqual(self.learning.opt_in(self.meter,ms(first)),self.token) # failed storage did not claim slot
        self.assertTrue(self.collect(row))
        examples=self.learning.snapshot(self.meter)['examples']
        self.assertEqual(len(examples),len(row[2]));self.assertEqual({e['observation_id'] for e in examples},{row[0].observation_id})
        self.assertIsNone(self.learning.opt_in(self.meter,ms(second)))
        self.assertFalse(self.collect(self.recorded_group(second)))
        self.learning.delete_all(self.meter,[{'id':e['id'],'expected_revision':e['revision']} for e in examples])
        self.store.initialize();self.learning=LearningStore(self.store)
        self.assertIsNone(self.learning.opt_in(self.meter,ms(second)))
        self.assertFalse(self.collect(self.recorded_group('2027-01-01T04:15:00+00:00')))
        self.assertEqual(self.learning.opt_in(self.meter,ms('2027-01-01T04:32:00+00:00')),self.token)
        self.assertTrue(self.collect(self.recorded_group('2027-01-01T04:32:00+00:00')))
        self.assertEqual(len(self.f.readings.history_snapshot(self.meter)['attempts']),5)

    def test_settings_api_cas_and_invalid_payloads_leave_previous_setting(self):
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url='http://localhost') as client:
            initial=client.get(self.path+'/status').json();self.assertEqual(initial['schedule_cron'],DEFAULT_CRON)
            for change in ({'schedule_cron':' 0 25 * * * ','schedule_timezone':'UTC'}, {'schedule_cron':'0 5 * * *','schedule_timezone':None},
                           {'schedule_cron':'0 5 * * *'}, {'schedule_cron':'0 5 * * *','schedule_timezone':'../etc/passwd'}):
                self.assertEqual(client.patch(self.path,json={'expected_revision':self.token,'enabled':True,**change}).status_code,422)
            saved=client.patch(self.path,json={'expected_revision':self.token,'enabled':True,'schedule_cron':' 0   5 * * * ','schedule_timezone':'UTC'})
            self.assertEqual(saved.status_code,200);body=saved.json();self.assertEqual(body['schedule_cron'],'0 5 * * *');self.assertEqual(body['schedule_timezone'],'UTC');self.assertEqual(body['revision'],self.token+1)
            self.assertEqual(client.patch(self.path,json={'expected_revision':self.token,'enabled':False}).status_code,409)
            self.assertFalse(self.collect(self.recorded_group('2027-01-01T05:10:00+00:00'))) # stale old revision
            self.assertEqual(self.learning.opt_in(self.meter,ms('2027-01-01T05:14:00+00:00')),self.token+1)
            disabled=client.patch(self.path,json={'expected_revision':self.token+1,'enabled':False}).json()
            self.assertFalse(disabled['enabled']);self.assertEqual(disabled['schedule_cron'],'0 5 * * *')
            self.assertIsNone(self.learning.opt_in(self.meter,ms('2027-01-01T05:14:00+00:00')))

    def test_v21_migration_keeps_examples_and_enabled_revision(self):
        self.assertTrue(self.collect(self.recorded_group('2027-01-01T05:12:00+00:00')))
        before=self.learning.snapshot(self.meter);e=before['examples'][0]
        self.learning.label(self.meter,e['id'],e['revision'],'confirmed','1.235')
        before=self.learning.snapshot(self.meter)
        with self.store.connect() as db:
            for column in ('schedule_cron','schedule_timezone','sampled_slot_ms'):
                db.execute('ALTER TABLE learning_settings DROP COLUMN '+column)
            db.execute('PRAGMA user_version=21')
        self.store.initialize();after=self.learning.snapshot(self.meter)
        self.assertEqual(after['examples'],before['examples']);self.assertEqual(after['revision'],before['revision'])
        self.assertTrue(after['enabled']);self.assertEqual(after['schedule_cron'],DEFAULT_CRON)
        self.assertEqual(after['schedule_timezone'],'local')
        with self.store.connect() as db:self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],23)
