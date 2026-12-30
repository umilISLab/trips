"""Python stand-in for validate-parlamint-particDesc.xsl (no saxon here)."""
import collections, sys
from lxml import etree
TEI="{http://www.tei-c.org/ns/1.0}"; XML="{http://www.w3.org/XML/1998/namespace}"
org_p='ParlaMint-IT-CD.TEI/ParlaMint-IT-CD-listOrg.xml'
per_p='ParlaMint-IT-CD.TEI/ParlaMint-IT-CD-listPerson.xml'
for schema, doc in [("ParlaMint-upstream/Schema/ParlaMint-listOrg.rng", org_p),
                    ("ParlaMint-upstream/Schema/ParlaMint-listPerson.rng", per_p)]:
    rng = etree.RelaxNG(etree.parse(schema))
    print(doc.split('/')[-1], 'RNG VALID' if rng.validate(etree.parse(doc)) else 'RNG INVALID')
    for e in list(rng.error_log)[:5]: print('   ', e.line, e.message)

org=etree.parse(org_p).getroot(); per=etree.parse(per_p).getroot()
events={}; orgs={}
for o in org.iter(f"{TEI}org"):
    oid=o.get(f"{XML}id"); fr=[]; to=[]
    for ev in o.iter(f"{TEI}event"):
        if ev.get(f"{XML}id"): events[ev.get(f"{XML}id")]=(ev.get("from"), ev.get("to"))
        if ev.get("from"): fr.append(ev.get("from"))
        if ev.get("to"): to.append(ev.get("to"))
    orgs[oid]=(min(fr) if fr else None, max(to) if to else None, o.get("role"))
LO,HI="1500-01-01","9999-12-31"
def key(a):
    rn=tuple(sorted((r.get(f"{XML}lang"),(r.text or "").strip()) for r in a.iter(f"{TEI}roleName")))
    return (a.get("role"), a.get("ref"), a.get("ana"), rn)
err=collections.Counter(); ex=collections.defaultdict(list)
def note(k,m):
    err[k]+=1
    if len(ex[k])<3: ex[k].append(m)
for p in per.iter(f"{TEI}person"):
    pid=p.get(f"{XML}id"); affs=[a for a in p if a.tag==f"{TEI}affiliation"]
    seen=set()
    for a in affs:
        k=key(a); f=a.get("from") or LO; t=a.get("to") or HI
        if (k,f,t) in seen: note("01 duplicate ERROR", f"{pid} {k} {f}..{t}")
        seen.add((k,f,t))
        ana=(a.get("ana") or "").lstrip("#")
        if ana in events:
            ef,et=events[ana]
            if a.get("from") and ef and a.get("from")<ef: note("13 from before event WARN", f"{pid} {ana} {a.get('from')}<{ef}")
            if a.get("to") and et and a.get("to")>et: note("13 to after event WARN", f"{pid} {ana} {a.get('to')}>{et}")
        elif a.get("ana"): note("bad ana ERROR", f"{pid} {ana}")
        ref=(a.get("ref") or "").lstrip("#")
        if ref in orgs:
            of,ot,orole=orgs[ref]
            if of and a.get("from") and a.get("from")<of: note("08 before org WARN", f"{pid} {ref} {a.get('from')}<{of}")
            if ot and a.get("to") and a.get("to")>ot: note("07 after org WARN", f"{pid} {ref} {a.get('to')}>{ot}")
            if orole=="government" and a.get("role") not in ("head","member","deputyHead","minister","deputyMinister"): note("16 role WARN", pid)
            if orole=="parliament" and a.get("role") in ("minister","deputyMinister"): note("15 role ERROR", pid)
        else: note("03 bad ref ERROR", f"{pid} {ref}")
    by=collections.defaultdict(list)
    for a in affs: by[key(a)].append((a.get("from") or LO, a.get("to") or HI))
    for k,items in by.items():
        for i,(f1,t1) in enumerate(items):
            for j,(f2,t2) in enumerate(items):
                if i!=j and f1>=f2 and t2>=t1 and not(f1==f2 and t1==t2):
                    note("01 covered ERROR", f"{pid} {k[0]} {k[1]} {f1}..{t1} in {f2}..{t2}"); break
        for i in range(len(items)):
            for j in range(i+1,len(items)):
                f1,t1=items[i]; f2,t2=items[j]
                if f1<t2 and f2<t1 and not(f1>=f2 and t2>=t1) and not(f2>=f1 and t1>=t2):
                    note(("01 overlap ERROR" if k[0]=="member" else "01 overlap WARN"),
                         f"{pid} {k[0]} {k[1]} {f1}..{t1} vs {f2}..{t2}")
    for a in affs:
        if a.get("role") in ("head","deputyHead","minister") and a.get("ref"):
            f=a.get("from") or LO; t=a.get("to") or HI
            if not any(b.get("role")=="member" and b.get("ref")==a.get("ref")
                       and (b.get("from") or LO)<=f and (b.get("to") or HI)>=t for b in affs):
                note("18 missing implied member ERROR", f"{pid} {a.get('role')} {a.get('ana')}")
print()
for k,v in sorted(err.items()):
    print(f"  {v:6}  {k}")
    for s in ex[k]: print(f"           e.g. {s}")
if not err: print("  clean")
sys.exit(1 if any("ERROR" in k for k in err) else 0)
