"""Paired, source-only retrieval probes; labels apply only to the listed checks."""
import argparse
from copy import copy
from pathlib import Path

from knowledge_graph.batch_retrieve import save_json
from .graph import HERE, build
from .recognize import Lexicon, source_foci
from .retrieve import candidates, expand

# (case name, C, expected present, expected absent). No automatic labels.
PROBES=[
    ("real cooling",None,"K4-HYS K3-STATE K5-INVALID K6-SCALE","K6-ROUTING K6-REQUESTS K1-STRTO"),
    ("anonymous thermostat","int f(int x){static int s;if(x>9)s=1;else if(x<6)s=0;return s;}","K4-HYS","K5-INVALID K6-SCALE"),
    ("misleading name","int hysteresis(int x){if(x>9)return 1;return 0;}","K4-BOUND","K4-HYS"),
    ("independent enable","int f(int x,int en){if(x>9)return 2;if(en && x>5)return 2;return 0;}","K4-BOUND","K4-HYS"),
    ("fan only","int f(int fan_duty){return fan_duty;}","","K5-INVALID K6-REQUESTS K6-ROUTING"),
    ("different functions","int f(int heat_request){return heat_request;} int g(int cool_request){return cool_request;}","","K6-REQUESTS"),
    ("independent commands","int f(int heating_request,int cooling_request){return heating_request+cooling_request;}","","K6-REQUESTS"),
    ("shared arbitration","int f(int heat_request,int cool_request){if(heat_request)return 1;else if(cool_request)return 2;return 0;}","K6-REQUESTS","K6-ROUTING"),
    ("command inputs","int f(int pump_cmd,int valve_cmd){return pump_cmd+valve_cmd;}","","K6-ROUTING"),
    ("command writes","int pump_cmd,valve_cmd;void f(void){pump_cmd=1;valve_cmd=0;}","K6-ROUTING","K6-REQUESTS"),
    ("two active switches","static int stuck_counter;int f(int a,int b){if(a&&b)stuck_counter++;return stuck_counter;}","","K5-STUCK"),
    ("same saved sample","static int last,stuck_counter;int f(int x){if(last==x)stuck_counter++;last=x;return stuck_counter;}","K5-STUCK","K4-HYS"),
    ("integer product","long f(unsigned short x,unsigned short y){return x*y;}","K1-PRODUCT","K1-STRTO"),
    ("integer shift","int f(int x,int k){return x<<k;}","K1-SHIFT K2-SHIFT","K1-DIV"),
    ("text parser called","long strtol(const char*,char**,int);long f(const char*s){return strtol(s,0,10);}","K1-STRTO","K1-PRODUCT"),
    ("unused declaration","long strtol(const char*,char**,int);int f(int x){return x;}","","K1-STRTO"),
    ("following calculation","int f(int relative_distance,int relative_speed){return relative_distance-relative_speed;}","K6-FOLLOW","K6-TARGET K6-BRAKE"),
    ("capacity health","int soh_from_capacity(int q,int initial){return 100*q/initial;}","K6-HEALTH","K6-SOC"),
    ("charge update","int update_soc(int soc,int battery_current){return soc-battery_current;}","K6-SOC","K6-HEALTH"),
    ("stateless completion predicate","int precharge_complete(int bus,int pack){return bus>=pack;}","K4-BOUND","K6-PRECHARGE K6-CONTACT"),
    ("precharge state transitions","static int stage;void precharge(void){switch(stage){case 0:stage=1;break;default:stage=0;}}","K6-PRECHARGE","K4-INTEGRATE"),
    ("floating runtime window","int f(double x,double center){return x<=center+0.25;}","K4-BOUND","K4-SELECT"),
    ("two eligible constraints","int f(int a,int b){if(b<a)return b;return a;}","K4-SELECT","K4-CLIP K4-BOUND"),
    ("one sided bound","int f(int x){return 14<x?14:x;}","K4-CLIP","K4-SELECT"),
    ("same selected object","int f(int en,int v){return en?v:v;}","K1-SAME-RESULT","K4-SELECT"),
    ("integer interface conversion","unsigned char f(int x){return (unsigned char)x;}","K1-NARROW","K2-NARROW"),
    ("capture after enable","static int h;int f(int u,int en){if(en)h=u;return h;}","K3-CAPTURE","K4-INTEGRATE"),
    ("qualified samples","static int v;int f(int flag){if(flag){if(v<11)++v;}else v=0;return v;}","K3-QUALIFY","K4-INTEGRATE K5-DEBOUNCE"),
    ("input dependent integral step","static double integral_term;void update(double error){integral_term+=error;}","K4-INTEGRATE","K3-QUALIFY"),
    ("sensor message expiry","int allow(unsigned frame_age,unsigned deadline){return deadline>frame_age;}","K5-AGE","K6-GATEWAY"),
    ("unrelated timer","int allow(unsigned elapsed,unsigned timeout){return timeout>elapsed;}","K4-BOUND","K5-AGE K6-GATEWAY"),
    ("displayed gear label","int gear_request(int x){return x;}","","K6-GEAR"),
    ("finite from integers","int f(short v){double t=v*0.125;return t<=10.0;}","K4-BOUND","K1-FINITE"),
    ("bounded product in this target","int f(short v){return v*13;}","","K1-PRODUCT"),
    ("dynamic divisor","int f(int numerator,int denom){return numerator/denom;}","K1-DIV","K4-QUOTIENT"),
    ("fixed resolution","int f(int numerator){return numerator/9;}","K4-QUOTIENT","K1-DIV"),
    ("strict subset of table","int f(unsigned i){int t[6]={0};return t[i%3u];}","K4-INDEX-DOMAIN","K1-ARRAY K1-DIV"),
    ("unsigned shift into a widened value","unsigned f(unsigned char x){return (unsigned)x<<4;}","","K1-SHIFT K2-SHIFT"),
]


def evaluate():
    g=build()
    lex=Lexicon(g)
    score={}
    details=[]
    for name,code,yes,no in PROBES:
        raw=code.encode() if code else (HERE.parents[1]/"test_code/kg_examples/BatteryCoolingControl.c").read_bytes()
        notes=[]
        scopes=source_foci(raw,lex,notes)
        if notes:
            raise ValueError(notes)
        def confirmed(scopes):
            return {k for k,rows in candidates(g,scopes,lex)[0].items() if any(r["status"]=="applicable" for r in rows)}
        selected=confirmed(scopes)
        modes={"full_graph":selected}
        for label,lexical in (("terms_only",True),("structure_only",False)):
            reduced=[]
            for f in scopes:
                clone=copy(f)
                clone.hits={k:v for k,v in f.hits.items() if k.startswith("lex/")==lexical}
                if lexical:
                    clone.joint_terms=[]
                reduced.append(clone)
            modes[label]=confirmed(reduced)
        topics={k for f in scopes for k in expand(g,f)[0] if g.nodes[k]["kind"]=="Term"}
        modes["any_topic_without_conditions"]={k for k,n in g.nodes.items() if n["kind"]=="ReviewCheck"
                                               and topics.intersection(g.targets(k,"ABOUT"))}
        for label,found in modes.items():
            tally=score.setdefault(label,dict(tp=0,tn=0,fp=0,fn=0))
            for expected,ids in ((True,yes.split()),(False,no.split())):
                for key in ids:
                    present=key in found
                    outcome=("tp" if present else "fn") if expected else ("fp" if present else "tn")
                    tally[outcome]+=1
                    details.append(dict(probe=name,check=key,expected=expected,variant=label,returned=present))
    return dict(scope="Selected positive/negative decisions on development probes. Unlabelled checks are unscored. Structure-only retains detectors, including detectors with operand terminology.",
                programs=len(PROBES),scores=score,decisions=details)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,required=True)
    output=parser.parse_args().out
    output.parent.mkdir(parents=True,exist_ok=True)
    result=evaluate()
    save_json(output,result)
    print(result["scores"])

