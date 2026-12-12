"""Summarize the TS benchmark (ghostfolio): mean tokens/calls/time per question and arm.
gw runs taken before a fix for that question are left out (see LATEST)."""
import csv, collections
import sys
BRANCH = '--branch' in sys.argv  # gw: only the runs made on the recursion branch (run ids R*)
rows = [r for r in csv.reader(open('bench/ts/runs.tsv'), delimiter='\t')][1:]
cal = {}
for r in rows:
    if r[0] == 'CAL' and (r[1] not in cal or (BRANCH and r[2] == '2') or (not BRANCH and r[2] == '1')):
        cal[r[1]] = int(r[3])
LATEST = {'Q1': ['3'], 'Q4': ['2'], 'Q6': ['3', '4'], 'Q11': ['2'], 'Q13': ['2'], 'Q14': ['2']}
agg = collections.defaultdict(list); score = collections.defaultdict(list)
for t, a, run, tok, c, ms, sc, *_ in rows:
    if t == 'CAL': continue
    if a == 'gw' and (run.startswith('M') or BRANCH != run.startswith('R')): continue
    if a == 'gw' and not BRANCH and t in LATEST and run not in LATEST[t]: continue
    agg[(t, a)].append((int(tok) - cal[a], int(c), int(ms)))
    score[(t, a)].append(sc.split()[0])
tot = collections.defaultdict(lambda: [0, 0, 0]); part = collections.Counter(); runs = collections.Counter()
print(f"{'':4} {'graphwine':>22} {'Graphify':>22} {'grep':>22}")
QS = [f'Q{i}' for i in range(1, 16)] if BRANCH else [f'Q{i}' for i in range(1, 15)]
for t in QS:
    line = [f"{t:4}"]; res = {}
    for a in ['gw', 'gfy', 'base']:
        v = agg[(t, a)]; m = [sum(x[k] for x in v) / len(v) for k in range(3)]; res[a] = m
        for k in range(3): tot[a][k] += m[k]
        part[a] += sum(s != 'full' for s in score[(t, a)]); runs[a] += len(v)
        line.append(f"{m[0]/1000:6.1f}K {m[1]:4.1f} {m[2]/1000:5.1f}s n{len(v)}")
    lose = [f"{a}:{['tok','calls','time'][k]}" for a in ['gfy', 'base'] for k in range(3) if res['gw'][k] > res[a][k] * 1.0001]
    print(" ".join(line), " behind " + ",".join(lose) if lose else "")
for a, n in [('gw', 'graphwine'), ('gfy', 'Graphify'), ('base', 'grep')]:
    print(f"{n:10} {tot[a][0]/1000:6.1f}K tokens {tot[a][1]:5.1f} calls {tot[a][2]/1000:6.0f}s  partial {part[a]}/{runs[a]}")
