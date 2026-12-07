"""V6.14 experimental: global LDA + direct OntoTIC, preserving V6.13.
Run: python src/ontotic_pipeline_v614.py corpus.xlsx lexicon.xlsx output_dir
Outputs are exploratory documentary profiles, not validated capabilities.
"""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.decomposition import LatentDirichletAllocation
from scipy.stats import spearmanr, kendalltau
from framework_core import (load_corpus, load_lexicon, vectorize, document_capability,
                            CORE, CODE_TO_CORE, npmi_coherence, topic_diversity, stability)

SEEDS = (42,52,62,72,82,92,102,112,122,132)
KS = (8,10,12,15)
TOPS = (10,20,30,40,50)
GAMMAS = (0,.25,.5,.75,1)
SHRINK = (0,5,10,20)

def normalize(x):
    x=np.asarray(x,float)
    z=x.sum(axis=1,keepdims=True)
    return np.divide(x,z,out=np.zeros_like(x),where=z>0)

def alignment(model, terms, forms, n):
    sets=[{f for f,m in forms.items() if any(CODE_TO_CORE.get(c)==cap for c in m)} for cap in CORE]
    S=np.zeros((len(model.components_),len(CORE)))
    audit=[]
    for k,w in enumerate(model.components_):
        A=set(terms[np.argsort(w)[::-1][:n]])
        for c,B in enumerate(sets):
            I=A&B; U=A|B
            S[k,c]=len(I)/len(U) if U else 0
            audit.append(dict(topic=k+1,capability=CORE[c],A="; ".join(sorted(A)),B="; ".join(sorted(B)),
                              intersection="; ".join(sorted(I)),size_a=len(A),size_b=len(B),
                              size_intersection=len(I),size_union=len(U),jaccard=S[k,c]))
    return S,audit

def hybrid(Q,L,gamma):
    # Conservative common support: no imputation of capability from topic alone.
    # Direct-only documents remain usable when gamma=0; topic-only baseline
    # is restricted to the same direct-evidence cohort for fair comparison.
    q,l=normalize(Q),normalize(L)
    valid=(L.sum(axis=1)>0)&((Q.sum(axis=1)>0) if gamma>0 else True)
    H=gamma*q+(1-gamma)*l
    H[~valid]=0
    return H,valid

def aggregate(H,valid,docs,actors,kappa):
    prior=H[valid].mean(axis=0) if valid.any() else np.zeros(len(CORE))
    rows=[]
    for a in actors:
        mask=np.array([d["actor"]==a for d in docs]); use=mask&valid
        n=int(use.sum()); N=int(mask.sum())
        raw=H[use].mean(axis=0) if n else np.full(len(CORE),np.nan)
        adj=(n*raw+kappa*prior)/(n+kappa) if n else raw
        rows.append(dict(actor=a,documents=N,signal_documents=n,coverage=n/N if N else 0,
                         **{"raw_"+c:v for c,v in zip(CORE,raw)},
                         **{c:v for c,v in zip(CORE,adj)}))
    return pd.DataFrame(rows)

def pair_similarity(frame):
    from itertools import combinations
    rows=[]
    for i,j in combinations(range(len(frame)),2):
        x=frame.loc[i,list(CORE)].to_numpy(float); y=frame.loc[j,list(CORE)].to_numpy(float)
        den=np.maximum(x,y).sum()
        s=np.minimum(x,y).sum()/den if np.isfinite(den) and den>0 else np.nan
        rows.append((frame.loc[i,"actor"],frame.loc[j,"actor"],s))
    return pd.DataFrame(rows,columns=["actor_a","actor_b","similarity"])

def main(corpus,lexicon,out):
    out.mkdir(parents=True,exist_ok=True)
    actors,docs=load_corpus(corpus); _,forms=load_lexicon(lexicon)
    v,X=vectorize([d["text"] for d in docs]); terms=v.get_feature_names_out()
    L=np.array([[dist[c] for c in CORE] for _,dist,_,_ in
                (document_capability(d["text"],forms) for d in docs)])
    profiles=[]; audits=[]; metrics=[]; pairframes=[]
    for k in KS:
        models=[]
        for seed in SEEDS:
            m=LatentDirichletAllocation(n_components=k,random_state=seed,learning_method="batch",
                max_iter=25,evaluate_every=-1,n_jobs=-1,doc_topic_prior=1/k,topic_word_prior=.01)
            theta=m.fit_transform(X); models.append(m)
            metrics.append(dict(k=k,seed=seed,npmi=npmi_coherence(m,X),diversity=topic_diversity(m),
                                perplexity_train=m.perplexity(X)))
            for top in TOPS:
                S,audit=alignment(m,terms,forms,top)
                audits.extend(dict(k=k,seed=seed,top=top,**r) for r in audit)
                Q=theta@S
                for gamma in GAMMAS:
                    H,valid=hybrid(Q,L,gamma)
                    for shrink in SHRINK:
                        p=aggregate(H,valid,docs,actors,shrink)
                        cfg=dict(k=k,seed=seed,top=top,gamma=gamma,shrink=shrink)
                        profiles.append(p.assign(**cfg))
                        pairframes.append(pair_similarity(p).assign(**cfg))
        st=stability(models)
        for r in metrics:
            if r["k"]==k:r["topic_stability"]=st
    p=pd.concat(profiles,ignore_index=True); pairs=pd.concat(pairframes,ignore_index=True)
    p.to_csv(out/"profiles.csv",index=False); pairs.to_csv(out/"pair_similarity.csv",index=False)
    pd.DataFrame(audits).to_csv(out/"jaccard_audit.csv",index=False)
    pd.DataFrame(metrics).to_csv(out/"lda_metrics.csv",index=False)
    p.groupby(["k","top","gamma","shrink","actor"])[list(CORE)].agg(["mean","std","count"]).to_csv(out/"profile_stability.csv")
    ranks=[]
    from itertools import combinations
    for cfg,g in pairs.groupby(["k","top","gamma","shrink"]):
        wide=g.pivot(index=["actor_a","actor_b"],columns="seed",values="similarity")
        for a,b in combinations(wide.columns,2):
            z=wide[[a,b]].dropna()
            if len(z)<2:continue
            A=set(z[a].nlargest(10).index); B=set(z[b].nlargest(10).index)
            ranks.append((*cfg,a,b,len(z),spearmanr(z[a],z[b]).statistic,kendalltau(z[a],z[b]).statistic,len(A&B)/len(A|B)))
    pd.DataFrame(ranks,columns=["k","top","gamma","shrink","seed_a","seed_b","pairs","spearman","kendall","top10_jaccard"]).to_csv(out/"ranking_stability.csv",index=False)

if __name__=="__main__":
    p=argparse.ArgumentParser(); p.add_argument("corpus",type=Path);p.add_argument("lexicon",type=Path);p.add_argument("out",type=Path)
    a=p.parse_args();main(a.corpus,a.lexicon,a.out)
