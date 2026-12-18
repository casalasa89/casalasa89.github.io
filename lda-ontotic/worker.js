/* Real Python motor running in a browser worker, not a mock. */
const BASE="https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";
const say=(progress,message)=>postMessage({kind:"progress",progress,message});
let pyReady;
async function init(){
  say(1,"Cargando Python WebAssembly y bibliotecas científicas. Primera ejecución: puede demorar.");
  importScripts(BASE+"pyodide.js");
  const py=await loadPyodide({indexURL:BASE});
  await py.loadPackage(["numpy","pandas","scipy","scikit-learn"]);
  py.FS.mkdirTree("/ontotic");
  const vendor=await fetch("engine/vendor.zip");
  if(!vendor.ok)throw new Error("Dependencias XLSX no disponibles");
  py.FS.writeFile("/ontotic/vendor.zip",new Uint8Array(await vendor.arrayBuffer()));
  py.FS.mkdirTree("/ontotic/src");
  const names=["framework_core.py","ontotic_pipeline_v614.py","evaluator.py"];
  for(const name of names){
    const r=await fetch("engine/"+name);
    if(!r.ok)throw new Error("No se pudo cargar el motor "+name);
    py.FS.writeFile("/ontotic/src/"+name,await r.text());
  }
  py.runPython("import sys\nsys.path.insert(0,'/ontotic/vendor.zip')\nsys.path.insert(0,'/ontotic/src')");
  return py;
}
async function bytes(file, url){
  if(file)return new Uint8Array(await file.arrayBuffer());
  const r=await fetch(url);
  if(!r.ok)throw Error("No se pudo cargar "+url);
  return new Uint8Array(await r.arrayBuffer());
}
onmessage=async e=>{
  try{
    const d=e.data;
    if(!pyReady)pyReady=init();
    const py=await pyReady;
    say(3,"Preparando corpus y diccionario");
    const folder="/ontotic/run-"+Date.now();
    py.FS.mkdirTree(folder);
    let corpusURL=d.mode==="demo"?"data/corpus_sintetico.xlsx":"https://raw.githubusercontent.com/casalasa89/OntoTIC-Corpus/e510b8cf63c7a608098bc689c0fef747d9d27e07/Corpus.xlsx";
    let lexURL=d.mode==="demo"?"data/tesauro_sintetico.xlsx":"https://raw.githubusercontent.com/casalasa89/OntoTIC-Ontologia/80a330a75f4a8723c7c7aad3eb5befa269880661/ontology/Diccionario_Semantico_OntoTIC_LDA_V613.xlsx";
    const [corpus,lex]=await Promise.all([bytes(d.corpus,corpusURL),bytes(d.lexicon,lexURL)]);
    py.FS.writeFile(folder+"/corpus.xlsx",corpus);
    py.FS.writeFile(folder+"/lexicon.xlsx",lex);
    py.globals.set("job_path",folder);py.globals.set("config_json",JSON.stringify(d.cfg));
    py.globals.set("names_json",JSON.stringify({corpus:d.corpus?.name||(d.mode==="demo"?"corpus_sintetico.xlsx":"Corpus.xlsx"),lexicon:d.lexicon?.name||(d.mode==="demo"?"tesauro_sintetico.xlsx":"Diccionario_Semantico_OntoTIC_LDA_V613.xlsx")}));
    py.globals.set("is_demo",d.mode==="demo");
    py.globals.set("js_progress",(p,m)=>say(Math.max(4,p),String(m)));
    await py.runPythonAsync(`import json
from pathlib import Path
from evaluator import run, parse_config
base=Path(job_path)
cfg=parse_config(json.loads(config_json))
s=run(base/'corpus.xlsx',base/'lexicon.xlsx',base/'results',cfg,js_progress,is_demo,json.loads(names_json))
`);
    const summary=JSON.parse(py.FS.readFile(folder+"/results/summary.json",{encoding:"utf8"}));
    const archive=py.FS.readFile(folder+"/results/resultados.zip");
    const payload=archive.slice().buffer;
    postMessage({kind:"done",summary,payload},[payload]);
  }catch(err){postMessage({kind:"error",message:String(err?.message||err).slice(0,1400)});}
};
