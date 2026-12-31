"""Public MQTT configuration/transport tests; no actual device or broker."""
import unittest
from reader.mqtt_transport import BrokerSettings,BrokerPolicy,apply_broker_settings

class TestBrokerPolicy(unittest.TestCase):
    def test_default_off_and_write_only_credentials(self):
        old=BrokerSettings()
        self.assertEqual(old.public(),{"enabled":False,"url":None,"has_credentials":False})
        updated=apply_broker_settings(old,{"url":"mqtts://192.168.10.2:8883","username":"fixture-user","password":"fixture-password"})
        self.assertEqual(updated.public(),{"enabled":False,"url":"mqtts://192.168.10.2","has_credentials":True})
        self.assertNotIn("fixture",repr(updated))

    def test_strict_literal_private_address_policy(self):
        p=BrokerPolicy()
        self.assertEqual(p.endpoint("mqtt://[fd00::1]:1883").url,"mqtt://[fd00::1]")
        self.assertEqual(p.endpoint("mqtt://10.1.2.3:1884/").url,"mqtt://10.1.2.3:1884")
        for bad in ("mqtt://127.0.0.1","mqtt://[::1]","mqtt://8.8.8.8","mqtt://localhost",
                    "mqtt://broker.local","mqtt://169.254.169.254","mqtt://[::ffff:192.168.1.1]",
                    "mqtt://192.168.1.2:0","mqtt://192.168.1.2:99999","mqtt://user:pass@192.168.1.2",
                    "mqtt://192.168.1.2/path","mqtt://192.168.1.2?x=secret","mqtt://[fd00::1%25eth0]",
                    "mqtt://192.168.1.2#fragment","http://192.168.1.2","mqtt://192.168.001.2"):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                p.endpoint(bad)

    def test_prevent_stored_credentials_authority_change(self):
        s=apply_broker_settings(BrokerSettings(),{"url":"mqtt://192.168.1.2","username":"u","password":"p","enabled":True})
        unchanged=apply_broker_settings(s,{"url":"mqtt://192.168.1.2:1883"})
        self.assertEqual(unchanged,s)
        for url in ("mqtts://192.168.1.2","mqtt://192.168.1.3","mqtt://192.168.1.2:1884"):
            with self.assertRaises(ValueError):
                apply_broker_settings(s,{"url":url})
        updated=apply_broker_settings(s,{"url":"mqtts://192.168.1.2","username":None,"password":None})
        self.assertFalse(updated.public()["has_credentials"])
        self.assertNotEqual(BrokerPolicy().endpoint(s.url).key,BrokerPolicy().endpoint(updated.url).key)
        with self.assertRaises(ValueError):
            apply_broker_settings(s,{"password":"new"})
        with self.assertRaises(ValueError):
            apply_broker_settings(s,{"url":None,"enabled":True,"username":None,"password":None})

import socket
import socketserver
import threading
import time
from contextlib import contextmanager
from reader.mqtt_transport import PahoTransport,reconcile_local
from reader.mqtt_output import OutputJournal,MqttReconciler,OutputSnapshot,MeterOutput,AcceptedObservation
from datetime import datetime,timezone
from tempfile import TemporaryDirectory
from dataclasses import replace

def read_exact(sock,count):
    data=b""
    while len(data)<count:
        chunk=sock.recv(count-len(data))
        if not chunk:raise EOFError
        data+=chunk
    return data

def variable_int(data,offset):
    n=0;factor=1
    while True:
        b=data[offset];offset+=1;n+=(b&127)*factor
        if not b&128:return n,offset
        factor*=128
        if factor>128**3:raise ValueError

def read_packet(sock):
    first=read_exact(sock,1)[0];length=b""
    for _ in range(4):
        b=read_exact(sock,1);length+=b
        if not b[0]&128:break
    n,_=variable_int(length,0)
    if n>16384:raise ValueError
    return first,read_exact(sock,n)

class ProtocolFixture(socketserver.BaseRequestHandler):
    def handle(self):
        server=self.server
        server.connections+=1
        self.request.settimeout(2)
        try:
            t,data=read_packet(self.request)
            if t!=0x10:raise AssertionError
            # Protocol name MQTT / version 5, clean-start flag.
            if data[:6]!=b"\x00\x04MQTT" or data[6]!=5 or data[7]&2!=2:
                raise AssertionError("not MQTTv5 clean-start")
            server.connect_packets.append(data)
            if server.mode=="no_connack":
                self.request.recv(1);return
            self.request.sendall(b"\x20\x03\x00\x00\x00")
            while True:
                t,data=read_packet(self.request)
                if t>>4==3:
                    length=int.from_bytes(data[:2],"big");topic=data[2:2+length].decode()
                    mid=data[2+length:4+length]
                    plen,offset=variable_int(data,4+length)
                    payload=data[offset+plen:].decode()
                    if t!=0x33:raise AssertionError("not retained QoS1 PUBLISH")
                    server.messages.append((topic,payload))
                    callback=getattr(server,"after_publish",None)
                    if callback is not None:
                        callback(topic,payload)
                    if server.mode=="negative_ack":
                        self.request.sendall(b"\x40\x04"+mid+b"\x87\x00")
                    elif server.mode=="lost_ack":
                        # Broker may already have retained payload; do not ACK.
                        if payload:server.retained[topic]=payload
                        else:server.retained.pop(topic,None)
                    else:
                        if payload:server.retained[topic]=payload
                        else:server.retained.pop(topic,None)
                        self.request.sendall(b"\x40\x02"+mid)
                elif t==0xE0:
                    return
                else:
                    raise AssertionError("unexpected MQTT packet")
        except (EOFError,ConnectionError,socket.timeout):
            pass
        except Exception as exc:
            server.errors.append(type(exc).__name__)

@contextmanager
def fixture(mode="normal"):
    # Disposable ephemeral loopback listener implements only tested protocol,
    # never contacts the user's broker, never uses real credentials.
    server=socketserver.ThreadingTCPServer(("127.0.0.1",0),ProtocolFixture)
    server.daemon_threads=True
    server.mode=mode;server.messages=[];server.retained={};server.errors=[]
    server.connections=0;server.connect_packets=[]
    worker=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.01},daemon=True)
    worker.start()
    try:yield server
    finally:
        server.shutdown();server.server_close();worker.join(timeout=1)
        if server.errors:raise AssertionError(server.errors)

def config(server,enabled=True):
    return BrokerSettings(enabled,f"mqtt://127.0.0.1:{server.server_address[1]}")
POLICY=BrokerPolicy(allow_loopback_for_tests=True)
TOPIC="water_meter_reader/test-installation/alpha/water"

class TestTransportProtocol(unittest.TestCase):
    def test_actual_mqttv5_puback_and_clean_connection(self):
        with fixture() as server:
            with PahoTransport(config(server),"test-installation",lambda:True,policy=POLICY,timeout=.3,budget=2) as transport:
                self.assertEqual(server.connections,0)
                self.assertTrue(transport.connect(),transport.failure)
                self.assertTrue(transport.publish(TOPIC,"12.345678",qos=1,retain=True),transport.failure)
                self.assertTrue(transport.publish(TOPIC,"",qos=1,retain=True),transport.failure)
            self.assertEqual(server.messages,[(TOPIC,"12.345678"),(TOPIC,"")])
            self.assertEqual(server.retained,{})
            self.assertEqual(server.connections,1)
            # Session expiry property encoded as 0x11 + uint32 zero.
            self.assertIn(b"\x11\x00\x00\x00\x00",server.connect_packets[0])

    def test_negative_puback_is_not_success_never_reuse(self):
        with fixture("negative_ack") as server:
            with PahoTransport(config(server),"test-installation",lambda:True,policy=POLICY,timeout=.3,budget=2) as transport:
                self.assertTrue(transport.connect(),transport.failure)
                self.assertFalse(transport.publish(TOPIC,"12.0",qos=1,retain=True))
                self.assertEqual(transport.failure,"publish_rejected")
                self.assertFalse(transport.connect())
                self.assertFalse(transport.publish(TOPIC,"13.0",qos=1,retain=True))
            self.assertEqual(server.messages,[(TOPIC,"12.0")])
            self.assertEqual(server.connections,1)
            self.assertEqual(server.retained,{})

    def test_lost_ack_aborts_no_automatic_replay(self):
        with fixture("lost_ack") as server:
            with PahoTransport(config(server),"test-installation",lambda:True,policy=POLICY,timeout=.15,budget=1) as transport:
                self.assertTrue(transport.connect(),transport.failure)
                start=time.monotonic()
                self.assertFalse(transport.publish(TOPIC,"12.0",qos=1,retain=True))
                self.assertLess(time.monotonic()-start,1)
                self.assertEqual(transport.failure,"delivery_uncertain")
                self.assertFalse(transport.connect())
                self.assertFalse(transport.publish(TOPIC,"13.0",qos=1,retain=True))
            self.assertEqual(server.messages,[(TOPIC,"12.0")])
            self.assertEqual(server.retained[TOPIC],"12.0")
            self.assertEqual(server.connections,1)

    def test_no_connack_timeout(self):
        with fixture("no_connack") as server:
            with PahoTransport(config(server),"test-installation",lambda:True,policy=POLICY,timeout=.15,budget=1) as transport:
                start=time.monotonic()
                self.assertFalse(transport.connect())
                self.assertLess(time.monotonic()-start,1)
                self.assertEqual(transport.failure,"connect_failed")
            self.assertEqual(server.messages,[])

    def test_off_and_revoked_never_network_and_exact_topic(self):
        with fixture() as server:
            with PahoTransport(config(server,False),"test-installation",lambda:True,policy=POLICY) as transport:
                self.assertFalse(transport.connect())
            with PahoTransport(config(server),"test-installation",lambda:False,policy=POLICY) as transport:
                self.assertFalse(transport.connect())
            self.assertEqual(server.connections,0)
            with PahoTransport(config(server),"test-installation",lambda:True,policy=POLICY) as transport:
                self.assertTrue(transport.connect())
                self.assertFalse(transport.publish("unrelated/topic","1",qos=1,retain=True))
            self.assertEqual(server.messages,[])

    def test_cleanup_only_transport_cannot_publish_new_state(self):
        with fixture() as server:
            with PahoTransport(config(server,False),"test-installation",lambda:True,cleanup=True,policy=POLICY) as transport:
                self.assertTrue(transport.connect())
                self.assertFalse(transport.publish(TOPIC,"12.0",qos=1,retain=True))
            self.assertEqual(server.messages,[])

    def test_proxy_support_fails_closed_before_connection(self):
        from unittest.mock import patch
        from paho.mqtt import client
        with fixture() as server,patch.object(client,"socks",object()):
            with PahoTransport(config(server),"test-installation",lambda:True,policy=POLICY) as transport:
                self.assertFalse(transport.connect())
                self.assertEqual(transport.failure,"proxy_support_not_allowed")
            self.assertEqual(server.connections,0)

    def test_authorization_loss_stops_socket(self):
        with fixture() as server:
            allowed=True
            with PahoTransport(config(server),"test-installation",lambda:allowed,policy=POLICY) as transport:
                self.assertTrue(transport.connect())
                allowed=False
                self.assertFalse(transport.publish(TOPIC,"12.0",qos=1,retain=True))
            self.assertEqual(server.messages,[])

    def test_worker_actual_transport_valid_only_and_cleanup(self):
        with fixture() as server,TemporaryDirectory() as directory:
            journal=OutputJournal(directory+"/owned.sqlite")
            try:
                reconciler=MqttReconciler("test-installation",journal)
                settings=config(server,False)
                key=POLICY.endpoint(settings.url).key
                snapshot=OutputSnapshot(1,False,None,False,())
                def load(): return snapshot
                self.assertEqual(reconcile_local(settings,reconciler,load,policy=POLICY).status,"disabled")
                self.assertEqual(server.connections,0)
                settings=replace(settings,enabled=True)
                m=MeterOutput("alpha","Synthetic meter",True,True,False,None,"waiting","unknown",0)
                snapshot=OutputSnapshot(2,True,key,True,(replace(m,demo=True),))
                self.assertEqual(reconcile_local(settings,reconciler,load,policy=POLICY).status,"ready")
                self.assertEqual(server.connections,0)
                snapshot=OutputSnapshot(3,True,key,True,(m,))
                self.assertEqual(reconcile_local(settings,reconciler,load,policy=POLICY).status,"ready")
                self.assertNotIn(TOPIC,server.retained) # baseline/calibration only
                accepted=AcceptedObservation(1,12345678,datetime(2026,1,1,12,tzinfo=timezone.utc))
                m=replace(m,latest_accepted=accepted,status="accepted",quality="good")
                snapshot=OutputSnapshot(4,True,key,True,(m,))
                self.assertEqual(reconcile_local(settings,reconciler,load,policy=POLICY,refresh=True).status,"ready")
                self.assertEqual(server.retained[TOPIC],"12.345678")
                prior_calls=len(server.messages)
                snapshot=OutputSnapshot(5,True,key,True,(replace(m,status="rejected",quality="uncertain",error_count=1),))
                reconcile_local(settings,reconciler,load,policy=POLICY)
                self.assertNotIn(TOPIC,[t for t,_ in server.messages[prior_calls:]])
                settings=replace(settings,enabled=False)
                snapshot=OutputSnapshot(6,False,key,True,(m,))
                server.mode="no_connack"
                result=reconcile_local(settings,reconciler,load,policy=POLICY,timeout=.15,budget=1)
                self.assertGreater(result.cleanup_pending,0)
                self.assertIn(TOPIC,server.retained)
                server.mode="normal"
                result=reconcile_local(settings,reconciler,load,policy=POLICY)
                self.assertEqual(result.status,"disabled")
                self.assertEqual(result.cleanup_pending,0)
                self.assertEqual(server.retained,{})
            finally:
                journal.close()

    def test_tls_verifies_certificate_and_ip_identity(self):
        import ssl,subprocess,shutil,os
        from unittest.mock import patch
        if not shutil.which("openssl"):
            self.skipTest("openssl needed for ephemeral test-only certificate")
        with TemporaryDirectory() as directory:
            cert=directory+"/server.pem";key=directory+"/server.key"
            wrong_cert=directory+"/wrong.pem";wrong_key=directory+"/wrong.key"
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                            "-subj","/CN=fixture","-addext","subjectAltName=IP:127.0.0.1",
                            "-keyout",key,"-out",cert],check=True,capture_output=True,timeout=10)
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                            "-subj","/CN=fixture","-addext","subjectAltName=IP:127.0.0.2",
                            "-keyout",wrong_key,"-out",wrong_cert],check=True,capture_output=True,timeout=10)
            server_context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_context.load_cert_chain(cert,key)
            class TLSFixtureServer(socketserver.ThreadingTCPServer):
                daemon_threads=True
                def get_request(self):
                    sock,address=super().get_request()
                    try:
                        sock.settimeout(1)
                        return server_context.wrap_socket(sock,server_side=True),address
                    except (ssl.SSLError,OSError):
                        sock.close()
                        raise
            server=TLSFixtureServer(("127.0.0.1",0),ProtocolFixture)
            server.mode="normal";server.messages=[];server.retained={};server.errors=[]
            server.connections=0;server.connect_packets=[]
            worker=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.01},daemon=True);worker.start()
            settings=BrokerSettings(True,f"mqtts://127.0.0.1:{server.server_address[1]}","fixture-user","fixture-password")
            try:
                # Not in system trust store. No MQTT CONNECT packet received.
                with PahoTransport(settings,"test-installation",lambda:True,policy=POLICY,timeout=.5,budget=2) as transport:
                    self.assertFalse(transport.connect())
                self.assertEqual(server.connect_packets,[])
                # Explicit test-only trusted fixture cert, IP SAN matches.
                with patch.dict(os.environ,{"SSL_CERT_FILE":cert}):
                    with PahoTransport(settings,"test-installation",lambda:True,policy=POLICY,timeout=.5,budget=2) as transport:
                        self.assertTrue(transport.connect(),transport.failure)
                        self.assertTrue(transport.publish(TOPIC,"12.0",qos=1,retain=True))
                self.assertEqual(server.retained[TOPIC],"12.0")
                self.assertEqual(len(server.connect_packets),1)
                self.assertIn(b"fixture-user",server.connect_packets[0])
                self.assertIn(b"fixture-password",server.connect_packets[0])
                # Trusted certificate for a different IP still fails identity.
                server_context.load_cert_chain(wrong_cert,wrong_key)
                with patch.dict(os.environ,{"SSL_CERT_FILE":wrong_cert}):
                    with PahoTransport(settings,"test-installation",lambda:True,policy=POLICY,timeout=.5,budget=2) as transport:
                        self.assertFalse(transport.connect())
                self.assertEqual(len(server.connect_packets),1,"never send credentials on failed TLS identity")
            finally:
                server.shutdown();server.server_close();worker.join(timeout=1)
            self.assertEqual(server.errors,[])

    def test_nonblocking_publish_remainder_aborts_without_draining(self):
        from unittest.mock import patch
        with fixture() as server:
            with PahoTransport(config(server),"test-installation",lambda:True,policy=POLICY,timeout=.3,budget=2) as transport:
                self.assertTrue(transport.connect(),transport.failure)
                client=transport._client
                # The first nonblocking socket write makes no progress. The
                # library has queued the PUBLISH but must never flush it later.
                with patch.object(client,"_sock_send",side_effect=BlockingIOError) as send:
                    self.assertFalse(transport.publish(TOPIC,"12.0",qos=1,retain=True))
                    self.assertEqual(send.call_count,1)
                    self.assertEqual(transport.failure,"delivery_uncertain")
                self.assertFalse(transport.publish(TOPIC,"13.0",qos=1,retain=True))
            self.assertEqual(server.messages,[])
            self.assertEqual(server.retained,{})
