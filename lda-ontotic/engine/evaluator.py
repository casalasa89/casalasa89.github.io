"""Interface adapter over the unchanged upstream OntoTIC V6.14 source."""
from __future__ import annotations
import csv, hashlib, itertools, json, platform, time, zipfile
from pathlib import Path
import numpy as np
import pandas as pd
import scipy, sklearn, openpyxl
from scipy.stats import spearmanr, kendalltau
from sklearn.decomposition import LatentDirichletAllocation
from framework_core import load_corpus, load_lexicon, vectorize, document_capability, CORE, npmi_coherence, topic_diversity
from ontotic_pipeline_v614 import alignment, hybrid, aggregate, SEEDS, KS, TOPS, GAMMAS, SHRINK
from sklearn.metrics.pairwise import cosine_similarity
from scipy.optimize import linear_sum_assignment

COMMIT = "79ec2146b7265740b48321c7235e271e7c846972"
ROOT = Path(__file__).resolve().parents[1]
def sha(p):
    h=hashlib.sha256()
    with open(p,'rb') as f:
        for b in iter(lambda:f.read(1<<20),b''): h.update(b)
    return h.hexdigest()
def parse_config(raw):
    keys = {"ks":(int,KS),"seeds":(int,SEEDS),"tops":(int,TOPS),"gammas":(float,GAMMAS),"shrinks":(float,SHRINK)}
    cfg={}
    for name,(cast,allowed) in keys.items():
        try: vals=list(dict.fromkeys(cast(x.strip()) for x in str(raw.get(name,"")).split(",") if x.strip()))
        except Exception: raise ValueError(f"Lista inválida: {name}")
        if not vals or any(v not in allowed for v in vals): raise ValueError(f"{name}: valores permitidos {list(allowed)}")
        cfg[name]=vals
    y1,y2=raw.get("year_from",""),raw.get("year_to","")
    cfg["year_from"]=int(y1) if y1 else None
    cfg["year_to"]=int(y2) if y2 else None
    if cfg["year_from"] and cfg["year_to"] and cfg["year_from"]>cfg["year_to"]: raise ValueError("El año inicial no puede superar al final.")
    return cfg
def finite(v):
    if isinstance(v,(float,np.floating)) and not np.isfinite(v): return None
    if isinstance(v,np.generic): return v.item()
    return v
def records(df):
    return [{k:finite(v) for k,v in r.items()} for r in df.to_dict("records")]
def write_df(out,name,df):
    p=out/name
    df.to_csv(p,index=False,mode="a" if p.exists() else "w",header=not p.exists(),encoding="utf-8")
def run(corpus,lexicon,out,cfg,progress=lambda *_:None,demo=False,input_names=None):
    start=time.time()
    out.mkdir(parents=True,exist_ok=True)
    progress(0,"Validando archivos y preparando corpus")
    actors,docs=load_corpus(corpus)
    _,forms=load_lexicon(lexicon)
    if len(set(actors))!=len(actors): raise ValueError("El listado de actores contiene duplicados.")
    if any(d["actor"] not in set(actors) for d in docs): raise ValueError("Hay documentos con actores ausentes de Cobertura 43.")
    before=len(docs)
    if cfg["year_from"] or cfg["year_to"]:
        def y_ok(d):
            try: y=float(d["year"]); return y.is_integer() and (cfg["year_from"] is None or y>=cfg["year_from"]) and (cfg["year_to"] is None or y<=cfg["year_to"])
            except (TypeError,ValueError): return False
        docs=[d for d in docs if y_ok(d)]
    if len(docs)<9: raise ValueError("El corpus necesita al menos 9 documentos válidos de 200 caracteres; el modelo original usa min_df=8.")
    if not forms: raise ValueError("No se encontró ninguna forma léxica.")
    vectorizer,X=vectorize([d["text"] for d in docs]); terms=vectorizer.get_feature_names_out()
    if len(terms)<max(20,max(cfg["tops"])): raise ValueError(f"Vocabulario insuficiente ({len(terms)} términos) para los parámetros solicitados.")
    progress(1,f"{len(docs)} documentos · {len(actors)} actores · {len(terms)} rasgos. Calculando ruta directa OntoTIC")
    L=np.array([[dist[c] for c in CORE] for _,dist,_,_ in (document_capability(d["text"],forms) for d in docs)])
    direct=int((L.sum(axis=1)>0).sum())
    if not direct: raise ValueError("El diccionario no aporta ninguna señal nuclear en el corpus.")
    pair_idx=np.array(list(itertools.combinations(range(len(actors)),2)),dtype=int).reshape(-1,2)
    total=len(cfg["ks"])*len(cfg["seeds"])
    metrics=[]; topics_preview=[]; profiles_preview=[]; pair_preview=[]; done=0
    for k in cfg["ks"]:
        components=[]; per_k=[]; configs={}
        for seed in cfg["seeds"]:
            progress(2+int(94*done/total),f"Entrenando LDA: K={k}, semilla {seed} ({done+1}/{total})")
            model=LatentDirichletAllocation(n_components=k,random_state=seed,learning_method="batch",max_iter=25,evaluate_every=-1,n_jobs=1,doc_topic_prior=1/k,topic_word_prior=.01)
            theta=model.fit_transform(X); components.append(model.components_.copy())
            metric={"k":k,"seed":seed,"npmi":npmi_coherence(model,X),"diversity":topic_diversity(model),"perplexity_train":model.perplexity(X)}
            per_k.append(metric)
            topicrows=[]
            for idx,w in enumerate(model.components_):
                p=w/w.sum()
                for rank,ind in enumerate(np.argsort(w)[::-1][:max(cfg["tops"])],1):
                    topicrows.append(dict(k=k,seed=seed,topic=idx+1,rank=rank,term=terms[ind],weight=p[ind],prevalence=theta[:,idx].mean()))
            write_df(out,"topics.csv",pd.DataFrame(topicrows))
            if not topics_preview: topics_preview=topicrows
            # Complete document-topic and topic-word probabilities, for audit.
            td=pd.DataFrame(theta,columns=[f"topic_{i+1}" for i in range(k)])
            td.insert(0,"actor",[d["actor"] for d in docs]); td.insert(0,"document_id",[d["id"] for d in docs])
            td.to_csv(out/f"theta_K{k}_seed{seed}.csv",index=False)
            beta=model.components_/model.components_.sum(axis=1,keepdims=True)
            pd.DataFrame(beta,columns=terms,index=[f"topic_{i+1}" for i in range(k)]).to_csv(out/f"beta_K{k}_seed{seed}.csv",index_label="topic")
            for top in cfg["tops"]:
                S,audit=alignment(model,terms,forms,top)
                write_df(out,"jaccard_audit.csv",pd.DataFrame(audit).assign(k=k,seed=seed,top=top))
                Q=theta@S
                for gamma in cfg["gammas"]:
                    H,valid=hybrid(Q,L,gamma)
                    for shrink in cfg["shrinks"]:
                        p=aggregate(H,valid,docs,actors,shrink)
                        context=dict(k=k,seed=seed,top=top,gamma=gamma,shrink=shrink)
                        write_df(out,"profiles.csv",p.assign(**context))
                        vec=p[list(CORE)].to_numpy(float)
                        a,b=vec[pair_idx[:,0]],vec[pair_idx[:,1]]
                        den=np.maximum(a,b).sum(axis=1)
                        sim=np.divide(np.minimum(a,b).sum(axis=1),den,out=np.full(len(den),np.nan),where=np.isfinite(den)&(den>0))
                        pair=pd.DataFrame({"actor_a":np.array(actors)[pair_idx[:,0]],"actor_b":np.array(actors)[pair_idx[:,1]],"similarity":sim})
                        write_df(out,"pair_similarity.csv",pair.assign(**context))
                        key=(top,gamma,shrink); configs.setdefault(key,[]).append((seed,vec,sim))
                        if not profiles_preview:
                            profiles_preview=records(p)
                            pair_preview=records(pair.sort_values("similarity",ascending=False).head(30))
            done+=1
        sims=[]
        for u,v in itertools.combinations(components,2):
            C=cosine_similarity(u,v); ri,ci=linear_sum_assignment(-C); sims.append(float(C[ri,ci].mean()))
        st=float(np.mean(sims)) if sims else np.nan
        for m in per_k: m["topic_stability"]=st
        metrics.extend(per_k)
        for (top,gamma,shrink), items in configs.items():
            rows=[]; rankrows=[]
            stack=np.stack([x[1] for x in items])
            for i,actor in enumerate(actors):
                for j,cap in enumerate(CORE):
                    vals=stack[:,i,j]; vals=vals[np.isfinite(vals)]
                    rows.append(dict(k=k,top=top,gamma=gamma,shrink=shrink,actor=actor,capability=cap,mean=float(vals.mean()) if len(vals) else None,std=float(vals.std(ddof=1)) if len(vals)>1 else None,count=len(vals)))
            write_df(out,"profile_stability.csv",pd.DataFrame(rows))
            for (sa,_,u),(sb,_,v) in itertools.combinations(items,2):
                valid=np.isfinite(u)&np.isfinite(v); ids=np.flatnonzero(valid)
                if len(ids)<2: continue
                a=set(ids[np.argsort(-u[ids],kind="stable")[:10]]); b=set(ids[np.argsort(-v[ids],kind="stable")[:10]])
                rankrows.append(dict(k=k,top=top,gamma=gamma,shrink=shrink,seed_a=sa,seed_b=sb,pairs=len(ids),spearman=spearmanr(u[ids],v[ids]).statistic,kendall=kendalltau(u[ids],v[ids]).statistic,top10_jaccard=len(a&b)/len(a|b)))
            if rankrows: write_df(out,"ranking_stability.csv",pd.DataFrame(rankrows))
    df=pd.DataFrame(metrics); df.to_csv(out/"lda_metrics.csv",index=False)
    grouped=df.groupby("k",as_index=False).agg(npmi_mean=("npmi","mean"),npmi_sd=("npmi","std"),diversity_mean=("diversity","mean"),perplexity_mean=("perplexity_train","mean"),topic_stability=("topic_stability","first"))
    eligible=grouped[(grouped.diversity_mean>=.75)&(grouped.topic_stability>=.65)]
    selected=int(eligible.sort_values(["npmi_mean","perplexity_mean"],ascending=[False,True]).iloc[0].k) if len(eligible) else None
    grouped.to_csv(out/"selection_k.csv",index=False)
    manifest={"version":"V6.14 experimental – interfaz del evaluador","upstream_commit":COMMIT,"demo_synthetic":demo,"corpus":{"name":(input_names or {}).get("corpus",Path(corpus).name),"sha256":sha(corpus)},"lexicon":{"name":(input_names or {}).get("lexicon",Path(lexicon).name),"sha256":sha(lexicon)},"config":cfg,"lda":{"learning_method":"batch","max_iter":25,"evaluate_every":-1,"doc_topic_prior":"1/K","topic_word_prior":.01,"n_jobs":1,"min_df":8,"max_df":.72,"max_features":6000,"ngram_range":[1,2]},"counts":{"documents_before_year_filter":before,"documents":len(docs),"actors":len(actors),"features":len(terms),"lexical_forms":len(forms),"documents_with_direct_signal":direct,"trainings":total,"configurations":total*len(cfg["tops"])*len(cfg["gammas"])*len(cfg["shrinks"])},"environment":{"python":platform.python_version(),"numpy":np.__version__,"pandas":pd.__version__,"scipy":scipy.__version__,"scikit-learn":sklearn.__version__,"openpyxl":openpyxl.__version__},"runtime_seconds":round(time.time()-start,2),"files_sha256":{p.name:sha(p) for p in sorted((ROOT/"src").glob("*.py"))},"limitations":["NPMI y perplejidad se calculan sobre entrenamiento; no son validación externa.","Similitud Jaccard y perfiles son señales documentales, no complementariedad verificada.","Estabilidad no estimable con una sola semilla.","El ranking de empates usa orden estable de pares; los CSV se organizan en formato largo.","No calcula E1–E4 ni regresión Firth."]}
    (out/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8")
    summary={"manifest":manifest,"metrics":records(df),"selection":records(grouped),"selected_k":selected,"topics":topics_preview,"profiles":profiles_preview,"pairs":pair_preview,"preview_config":{"k":cfg["ks"][0],"seed":cfg["seeds"][0],"top":cfg["tops"][0],"gamma":cfg["gammas"][0],"shrink":cfg["shrinks"][0]}}
    (out/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,allow_nan=False,default=finite),encoding="utf-8")
    progress(97,"Empaquetando resultados y manifiesto reproducible")
    with zipfile.ZipFile(out/"resultados.zip","w",zipfile.ZIP_DEFLATED,compresslevel=5) as z:
        for p in sorted(out.iterdir()):
            if p.is_file() and p.name!="resultados.zip":z.write(p,p.name)
    progress(100,"Resultados listos")
    return summary
