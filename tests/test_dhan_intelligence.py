from copy import deepcopy
from datetime import datetime,date,timedelta
from unittest import TestCase
from unittest.mock import patch,Mock
from nexus_titan.data import dhan_intelligence as a
from nexus_titan.data.kite_readonly import IST
from test_dhan_readonly import CSV,EXPIRY

NOW=datetime(2026,12,23,19,tzinfo=IST)
def profile():
    return dict(dhanClientId="123",dataPlan="Active",tokenValidity="24/12/2026 11:16",dataValidity="2027-01-22 23:59:59.0")

def chain():
    def leg(i):
        return dict(security_id=i,last_price=100,oi=200 if i==101 else 300,
                    previous_oi=100,volume=500,implied_volatility=15,
                    top_bid_price=99.95,top_ask_price=100.05,
                    greeks=dict(delta=.5 if i==101 else -.5,gamma=.002,theta=-5,vega=3))
    return {"status":"success","data":{"last_price":24005,"oc":{"24000.000000":{"ce":leg(101),"pe":leg(102)}}}}

def sample(start,rolling=False):
    stamp=int(start.replace(hour=9,minute=15).timestamp())
    result=dict(open=[100,101],high=[102,103],low=[98,100],close=[101,102],volume=[100,200],timestamp=[stamp,stamp+60])
    if rolling:
        result.update(iv=[12,13],oi=[100,100],spot=[24000,24010],strike=[24000,24050])
    return result

class IntelligenceTests(TestCase):
    def test_expiry(self):
        self.assertEqual(a.expiry_list({"status":"success","data":["2027-01-01","2026-12-29"]},NOW.date()),[EXPIRY,date(2027,1,1)])
    def test_expiry_rejects(self):
        for v in ([],["2026-12-29"]*2,["2026-12-01"],["2026-1-1"],[True]):
            with self.subTest(v=v),self.assertRaises(Exception):
                a.expiry_list({"status":"success","data":v},NOW.date())
    def test_chain_summary(self):
        out=a.chain_summary(chain(),CSV,"NIFTY",EXPIRY,NOW)
        self.assertEqual((out["pcr"],out["atm"],out["atm_lot"]),("1.5000","24000.000000",10))
        self.assertEqual(out["freshness"],"UNVERIFIED_SNAPSHOT")
        self.assertNotIn("id",out["atm_ce"])
    def test_invalid_chain(self):
        for key,value in (("security_id",102),("oi",True),("implied_volatility",float("nan")),("volume",-1),("last_price","100"),("greeks",{})):
            p=chain()
            p["data"]["oc"]["24000.000000"]["ce"][key]=value
            with self.subTest(key=key),self.assertRaises(Exception):
                a.chain_summary(p,CSV,"NIFTY",EXPIRY,NOW)
    def test_duplicate_strike(self):
        p=chain()
        p["data"]["oc"]["24000"]=deepcopy(p["data"]["oc"]["24000.000000"])
        with self.assertRaises(Exception):a.chain_summary(p,CSV,"NIFTY",EXPIRY,NOW)
    def test_master_mismatch(self):
        with self.assertRaises(Exception):a.chain_summary(chain(),CSV,"BANKNIFTY",EXPIRY,NOW)
    def test_illiquid(self):
        p=chain()
        p["data"]["oc"]["24000.000000"]["ce"]["top_bid_price"]=0
        self.assertEqual(a.chain_summary(p,CSV,"NIFTY",EXPIRY,NOW)["liquid_pairs"],0)
    def test_zero_oi(self):
        p=chain();p["data"]["oc"]["24000.000000"]["ce"]["oi"]=0
        self.assertIsNone(a.chain_summary(p,CSV,"NIFTY",EXPIRY,NOW)["pcr"])
    def test_historical(self):
        start=NOW-timedelta(days=7)
        self.assertEqual(a.candles(sample(start),start.replace(hour=0),NOW,interval=1)["rows"],2)
    def test_rolling(self):
        start=NOW-timedelta(days=42)
        p={"data":{"ce":sample(start,True),"pe":None}}
        out=a.candles(p,start.replace(hour=0),NOW,interval=1,rolling=True)
        self.assertEqual(out["rolling_strike_changes"],1)
    def test_bad_history(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        for field,value in (("close",[200,300]),("volume",[1]),("timestamp",[1,2]),("open",[True,False]),("low",[float("inf"),1])):
            p=sample(start);p[field]=value
            with self.subTest(field=field),self.assertRaises(Exception):a.candles(p,start,NOW,interval=1)
    def test_timestamp_duplicate(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        p=sample(start);p["timestamp"][1]=p["timestamp"][0]
        with self.assertRaises(Exception):a.candles(p,start,NOW,interval=1)
    def test_no_approval(self):
        with patch.object(a,"_read") as read:
            with self.assertRaises(Exception):a.survey("123","token")
            read.assert_not_called()
    def test_profile_failure(self):
        with patch.object(a,"_read",side_effect=RuntimeError("private token")),patch.object(a,"_post") as post:
            with self.assertRaisesRegex(a.Denied,"PROFILE_OR_MASTER"):a.survey("123","token",authorized=True,clock=lambda:NOW)
            post.assert_not_called()
    def test_full_survey(self):
        def response(route,c,t,body):
            if route=="expiry":return {"status":"success","data":[EXPIRY.isoformat()]}
            if route=="chain":
                data=chain()
                if body["UnderlyingScrip"]==25:
                    for side in ("ce","pe"):
                        data["data"]["oc"]["24000.000000"][side]["security_id"]+=100
                return data
            start=datetime.fromisoformat(body["fromDate"]).replace(tzinfo=IST)
            if route=="intraday":return sample(start)
            return {"data":{("ce" if body["drvOptionType"]=="CALL" else "pe"):sample(start,True)}}
        with patch.object(a,"_read",side_effect=[profile(),CSV.replace(b"\n",b"\n",1)+CSV.splitlines(True)[1].replace(b"NIFTY",b"BANKNIFTY").replace(b"101,",b"201,")+CSV.splitlines(True)[2].replace(b"NIFTY",b"BANKNIFTY").replace(b"102,",b"202,")]),patch.object(a,"_post",side_effect=response) as post:
            pause=Mock()
            out=a.survey("123","token",authorized=True,clock=lambda:NOW,pause=pause)
            self.assertEqual(out["requests"],10)
            self.assertEqual(pause.call_count,9)
            self.assertEqual(post.call_count,10)
            self.assertEqual(out["results"]["NIFTY_CHAIN"]["status"],"PASS_SCHEMA")
            self.assertEqual(out["results"]["BANKNIFTY_CHAIN"]["status"],"PASS_SCHEMA")
            self.assertEqual(out["results"]["BANKNIFTY_ROLLING_PUT"]["status"],"PASS_SCHEMA")
            self.assertNotIn("token",str(out))
    def test_rate_stop(self):
        with patch.object(a,"_read",side_effect=[profile(),CSV]),patch.object(a,"_post",side_effect=a.Denied("HTTP_429")) as post:
            out=a.survey("123","token",authorized=True,clock=lambda:NOW,pause=Mock())
            self.assertEqual(post.call_count,1)
            self.assertEqual(out["results"]["BANKNIFTY_INTRADAY"]["status"],"SKIPPED_AUTH_OR_LIMIT")
    def test_transport_allowlist(self):
        with patch.object(a,"HTTPSConnection") as conn:
            with self.assertRaises(a.Denied):a._post("orders","123","token",{})
            conn.assert_not_called()
    def test_transport_headers(self):
        with patch.object(a,"HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=200;response.read.return_value=b'{"status":"success"}'
            a._post("chain","123","token",{})
            request=conn.return_value.request.call_args
            self.assertEqual(request.args[:2],("POST","/v2/optionchain"))
            self.assertEqual(request.args[3]["client-id"],"123")
            conn.return_value.close.assert_called_once()
    def test_duplicate_json_key(self):
        with patch.object(a,"HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=200;response.read.return_value=b'{"data":1,"data":2}'
            with self.assertRaises(Exception):a._post("chain","123","token",{})

    def test_index_without_volume(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        for volume in (None,[]):
            p=sample(start)
            p["volume"]=volume
            out=a.candles(p,start,NOW,interval=1)
            self.assertEqual(out["volume_status"],"NOT_PROVIDED")
    def test_chart_gap(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        p=sample(start);p["timestamp"][1]+=60
        self.assertEqual(a.candles(p,start,NOW,interval=1)["interior_missing"],1)
    def test_chart_diagnostics(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        p=sample(start);p["timestamp"][0]=0;p["private"]="token"
        with self.assertRaisesRegex(a.Denied,"TIMESTAMP_RANGE") as caught:
            a.checked(p,"intraday",lambda:a.candles(p,start,NOW,interval=1))
        self.assertEqual(caught.exception.shape["timestamp"],2)
        self.assertNotIn("token",str(caught.exception.shape))
    def test_http_error_sanitized(self):
        with patch.object(a,"HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=400
            response.read.return_value=b'{"errorCode":"DH-905","errorMessage":"secret"}'
            with self.assertRaisesRegex(a.Denied,"HTTP_400") as caught:
                a._post("rolling","123","token",{})
            self.assertEqual(caught.exception.code,"DH-905")
            self.assertNotIn("secret",str(caught.exception))
    def test_chain_diagnostics(self):
        p=chain();p["data"]["oc"]["24000.000000"]["pe"]=None
        with self.assertRaisesRegex(a.Denied,"CHAIN_LEG") as caught:
            a.checked(p,"chain",lambda:a.chain_summary(p,CSV,"NIFTY",EXPIRY,NOW))
        self.assertEqual(caught.exception.shape,{"strikes":1,"paired_objects":0})

    def test_exact_decimal_epoch(self):
        from decimal import Decimal
        start=(NOW-timedelta(days=7)).replace(hour=0)
        p=sample(start)
        expected=a.candles(p,start,NOW,interval=1)
        p["timestamp"]=[Decimal(str(x)+".0") for x in p["timestamp"]]
        self.assertEqual(a.candles(p,start,NOW,interval=1),expected)
        self.assertEqual(a.shape(p,"intraday","ce")["timestamp_kinds"],{"INTEGRAL_DECIMAL":2})
    def test_reject_bad_epoch_forms(self):
        from decimal import Decimal
        for value,label in ((Decimal("1760000000.1"),"TIMESTAMP_FRACTIONAL"),
                            (1760000000000,"TIMESTAMP_RANGE"),
                            ("1760000000","TIMESTAMP_TYPE"),(True,"TIMESTAMP_TYPE"),
                            (Decimal("NaN"),"TIMESTAMP_RANGE")):
            with self.subTest(value=value),self.assertRaisesRegex(a.Denied,label):
                a.epoch_seconds(value)
    def test_off_minute_not_rounded(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        p=sample(start);p["timestamp"][0]+=1
        with self.assertRaisesRegex(a.Denied,"TIMESTAMP_ALIGNMENT"):
            a.candles(p,start,NOW,interval=1)
    def test_leg_exact_decimal_count(self):
        from decimal import Decimal
        p=chain()
        row=p["data"]["oc"]["24000.000000"]["ce"]
        row["oi"]=Decimal("200.0")
        self.assertEqual(a.chain_summary(p,CSV,"NIFTY",EXPIRY,NOW)["pcr"],"1.5000")
        row["oi"]=Decimal("200.5")
        with self.assertRaisesRegex(a.Denied,"LEG_OI"):
            a.chain_summary(p,CSV,"NIFTY",EXPIRY,NOW)
    def test_leg_specific_greek(self):
        p=chain();p["data"]["oc"]["24000.000000"]["ce"]["greeks"]["gamma"]=-1
        with self.assertRaisesRegex(a.Denied,"LEG_GAMMA"):
            a.chain_summary(p,CSV,"NIFTY",EXPIRY,NOW)
    def test_dh905_hint_is_fixed_field_name(self):
        with patch.object(a,"HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=400
            response.read.return_value=b'{"errorCode":"DH-905","errorMessage":"securityId invalid. private token, unknownField"}'
            with self.assertRaisesRegex(a.Denied,"HTTP_400") as caught:
                a._post("rolling","123","token",{})
            self.assertEqual(caught.exception.hints,["securityId"])
            self.assertNotIn("private",str(caught.exception))
