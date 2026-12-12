import csv,collections,sys
rows=[r for r in csv.reader(open('bench/runs2.tsv'),delimiter='\t')][1:]
cal={r[1]:int(r[3]) for r in rows if r[0]=='CAL'}
latest={'T4':['3','4','5'],'T9':['3'],'T11':['3','4','5','6']}
agg=collections.defaultdict(list)
for t,a,run,tok,c,ms,*_ in rows:
    if t=='CAL': continue
    tok=int(tok); tok = tok-cal[a] if tok>100000 else tok
    if a=='gw' and t in latest and run not in latest[t]: continue
    agg[(t,a)].append((tok,int(c),int(ms)))
tot=collections.defaultdict(lambda:[0,0,0]); res={}
for i in range(1,14):
    t=f"T{i}"; line=[t]
    for a in ['gw','gfy','base']:
        v=agg[(t,a)]; m=[sum(x[k] for x in v)/len(v) for k in range(3)]
        res[(t,a)]=m
        for k in range(3): tot[a][k]+=m[k]
        line.append(f"{m[0]:6.0f}/{m[1]:.1f}/{m[2]/1000:4.1f}s n{len(v)}")
    lose=[f"{a}:{['tok','calls','time'][k]}" for a in ['gfy','base'] for k in range(3) if res[(t,'gw')][k]>res[(t,a)][k]*1.0001]
    print("  ".join(line), " LOSE:"+",".join(lose) if lose else "")
for a in tot: print(a, [round(x) for x in tot[a]])
