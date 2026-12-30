"""Grade the call edges of gw and Graphify against jedi, a static analyser independent of both (it only reads the code).

usage: python score.py ROOT_WITH_GW_INDEX ROOT_WITH_GRAPHIFY_OUT [-v]     needs: pip install jedi
Both roots are copies of the same commit; run `gw stats` in the first and `graphify update .` in the second before.
The jedi pass is cached in the temp folder.
"""
import ast,os,sys,tempfile,json,sqlite3,pickle,collections,hashlib
import jedi
A,B=sys.argv[1:3]; V="-v" in sys.argv
SKIP={"migrations","alembic","node_modules","graphify-out",".graphwine",".git","venv"}
files=[]
for b,ds,fs in os.walk(A):
    ds[:]=[d for d in ds if d not in SKIP and not d.startswith(".")]
    files+=[os.path.relpath(os.path.join(b,f),A) for f in fs if f.endswith(".py")]
funcs={}  # (file, def line) -> top-level-most function (file, qualname)
spans={}; hasinit=set(); trees={}
def visit(n,f,q,outer):
    for c in ast.iter_child_nodes(n):
        if isinstance(c,(ast.FunctionDef,ast.AsyncFunctionDef)):
            o=outer or (f,".".join(q+[c.name]))
            start=min([c.lineno]+[d.lineno for d in c.decorator_list])
            funcs[(f,c.lineno)]=o; spans.setdefault(f,[]).append((start,c.end_lineno,o,c.lineno))
            if c.name=="__init__" and q: hasinit.add((f,q[-1]))
            visit(c,f,q+[c.name],o)
        elif isinstance(c,ast.ClassDef): visit(c,f,q+[c.name],outer)
        else: visit(c,f,q,outer)
for f in files:
    try: trees[f]=ast.parse(open(os.path.join(A,f),encoding="utf8").read())
    except SyntaxError: continue
    visit(trees[f],f,[],None)
def at(f,line):
    c=[s for s in spans.get(f,()) if s[0]<=line<=s[1]]
    return max(c,key=lambda s:s[0])[2] if c else None
cache=os.path.join(tempfile.gettempdir(),"gw-truth-"+hashlib.md5(A.encode()).hexdigest()+".pkl")
if os.path.exists(cache): truth=pickle.load(open(cache,"rb"))
else:
    truth={}; proj=jedi.Project(A)
    for f,t in trees.items():
        s=jedi.Script(path=os.path.join(A,f),project=proj)
        for n in ast.walk(t):
            if not isinstance(n,ast.Call): continue
            fn=n.func
            if isinstance(fn,ast.Name): pos=(fn.lineno,fn.col_offset)
            elif isinstance(fn,ast.Attribute): pos=(fn.end_lineno,fn.end_col_offset-len(fn.attr.encode()))
            else: continue
            src=at(f,n.lineno)
            if not src: continue
            try: ds=s.goto(*pos,follow_imports=True)
            except Exception: continue
            for d in ds:
                p=str(d.module_path or "")
                if not p.startswith(A+os.sep): continue
                k=(os.path.relpath(p,A),d.line)
                if d.type=="function" and k in funcs: truth.setdefault((src,funcs[k]),(f,n.lineno))
                elif d.type=="class":
                    q=(k[0],d.name)
                    if q in hasinit: truth.setdefault((src,(k[0],d.name+".__init__")),(f,n.lineno))
    pickle.dump(truth,open(cache,"wb"))
truth={k:v for k,v in truth.items() if k[0]!=k[1]}
# gw
db=sqlite3.connect(os.path.join(A,".graphwine","graph.db")); 
N={}
for i,f,l,nm in db.execute("select id,file,line,short from nodes where kind!='ext' and line>0"):
    f=os.path.relpath(f,A) if os.path.isabs(f) else f
    N[i]=next((o for s,e,o,d in spans.get(f,()) if s==l or d==l),None)
gw={}
for a,b,k,c in db.execute("select src,dst,kind,conf from edges where kind in('call','async')"):
    if N.get(a) and N.get(b) and N[a]!=N[b]: gw[(N[a],N[b])]=c
# graphify
g=json.load(open(os.path.join(B,"graphify-out","graph.json"))); L=g.get("links") or g["edges"]
M={}
for n in g["nodes"]:
    f=n.get("source_file") or ""; l=int(str(n.get("source_location") or "L0").strip("L").split("-")[0] or 0)
    f=os.path.relpath(f,B) if os.path.isabs(f) else f
    if (f,l) in funcs: M[n["id"]]=funcs[(f,l)]
    else:
        o=next((o for s,e,o,d in spans.get(f,()) if s==l),None)
        if o: M[n["id"]]=o
        elif (f,n["label"].strip("()")) in hasinit: M[n["id"]]=(f,n["label"].strip("()")+".__init__")
gf={}
for e in L:
    if e.get("relation") in("calls","indirect_call","uses") :
        a,b=M.get(e["source"]),M.get(e["target"])
        if a and b and a!=b and e["relation"]!="uses": gf[(a,b)]=e.get("confidence")
istest=lambda f:"/tests/" in "/"+f or os.path.basename(f).startswith("test") or f.endswith("_tests.py") or "conftest" in f
print(os.path.basename(A) , "calls resolved by jedi:",len(truth))
for lab,fil in (("app code",lambda k:not istest(k[0][0])),("tests",lambda k:istest(k[0][0]))):
    T={k for k in truth if fil(k)}
    for nm,E in (("graphwine",gw),("graphify",gf)):
        X={k for k in E if fil(k)}
        print(f"  {lab:9} {nm:10} found {len(T&X)}/{len(T)} = {100*len(T&X)/max(1,len(T)):.0f}%   extra edges jedi has not: {len(X-T)}")
if V:
    print("MISSED by gw:"); [print("  ",k[0][1],"->",k[1],truth[k], "| graphify has it" if k in gf else "") for k in sorted(truth) if k not in gw]
    print("EXTRA gw:"); [print("  ",k[0],"->",k[1],gw[k]) for k in sorted(gw) if k not in truth]
    print("graphify only (not gw, not jedi):"); [print("  ",k[0],"->",k[1],gf[k]) for k in sorted(gf) if k not in gw and k not in truth]
