"use client";
import { FormEvent, useEffect, useState } from "react";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:48000";
type Doc = {id:string,title:string,status:string,source_type:string,version:number,error?:string};
type Hit = {chunk_id:string,document_id:string,title:string,snippet:string,score:number,source_type:string};
type Alert = {id:string,message:string,read:boolean,created_at:string};
type Saved = {id:string,name:string,query:string,filters:Record<string,unknown>,alerts_enabled:boolean};

async function call(path:string, token:string, init:RequestInit={}) {
  const response = await fetch(API + path, {...init, headers:{Authorization:`Bearer ${token}`,...init.headers}});
  if (!response.ok) throw new Error((await response.text()) || response.statusText);
  return response.status === 204 ? null : response.json();
}

export default function Home() {
  const [token,setToken]=useState(""); const [email,setEmail]=useState("demo@local.test");
  const [password,setPassword]=useState("local-password"); const [docs,setDocs]=useState<Doc[]>([]);
  const [query,setQuery]=useState(""); const [hits,setHits]=useState<Hit[]>([]);
  const [alerts,setAlerts]=useState<Alert[]>([]); const [saved,setSaved]=useState<Saved[]>([]);
  const [sourceFilter,setSourceFilter]=useState("");
  const [mode,setMode]=useState("hybrid"); const [tab,setTab]=useState("search"); const [message,setMessage]=useState("");
  useEffect(()=>setToken(localStorage.getItem("token")||""),[]);
  useEffect(()=>{if(token) call("/documents",token).then(setDocs).catch(()=>{})},[token]);
  async function auth(register=false) {
    try {
      let result;
      if(register) result=await fetch(API+"/auth/register",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({email,password})}).then(async r=>{if(!r.ok)throw Error(await r.text());return r.json()});
      else {const body=new URLSearchParams({username:email,password});
        result=await fetch(API+"/auth/token",{method:"POST",body}).then(async r=>{if(!r.ok)throw Error(await r.text());return r.json()});}
      localStorage.setItem("token",result.access_token); setToken(result.access_token); setMessage("");
    } catch(e:any){setMessage(e.message)}
  }
  async function search(e:FormEvent){e.preventDefault();try{const source=sourceFilter?`&source_type=${encodeURIComponent(sourceFilter)}`:"";
    const x=await call(`/search?q=${encodeURIComponent(query)}&mode=${mode}${source}`,token);setHits(x.hits)}catch(e:any){setMessage(e.message)}}
  async function saveSearch(){const name=window.prompt("Saved search name",query);if(!name)return;
    try{await call("/saved-searches",token,{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name,query,filters:sourceFilter?{source_type:[sourceFilter]}:{},alerts_enabled:true})});setMessage("Saved; alerts enabled")}
    catch(e:any){setMessage(e.message)}}
  async function upload(e:FormEvent<HTMLFormElement>){e.preventDefault();const data=new FormData(e.currentTarget);
    try{await call("/documents/upload",token,{method:"POST",body:data});setMessage("Import queued");setTimeout(()=>call("/documents",token).then(setDocs),1200)}
    catch(e:any){setMessage(e.message)}}
  async function note(e:FormEvent<HTMLFormElement>){e.preventDefault();const data=new FormData(e.currentTarget);
    try{await call("/documents/note",token,{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({title:data.get("title"),content:data.get("content"),source_type:"note"})});setMessage("Note queued")}
    catch(e:any){setMessage(e.message)}}
  if(!token) return <main className="auth"><section><h1>Kite</h1><p>Your private knowledge, instantly retrievable.</p>
    <input value={email} onChange={e=>setEmail(e.target.value)} placeholder="Email"/><input type="password" value={password} onChange={e=>setPassword(e.target.value)}/>
    <div><button onClick={()=>auth()}>Sign in</button><button className="ghost" onClick={()=>auth(true)}>Create account</button></div><small>{message}</small></section></main>;
  return <main><header><strong>Kite</strong><nav>{["search","documents","import","alerts","admin"].map(x=><button key={x} className={tab===x?"active":""} onClick={()=>{setTab(x);if(x==="alerts"){call("/alerts",token).then(setAlerts);call("/saved-searches",token).then(setSaved)}}}>{x}</button>)}</nav>
    <button className="ghost" onClick={()=>{localStorage.removeItem("token");setToken("")}}>Sign out</button></header>
    <div className="shell"><aside><h3>Library</h3><p>{docs.length} documents</p><p>{docs.filter(x=>x.status==="ready").length} indexed</p><h3>Sources</h3>
      {[...new Set(docs.map(x=>x.source_type))].map(x=><span key={x} className="tag">{x}</span>)}</aside>
    <section className="content">{message&&<div className="notice">{message}</div>}
    {tab==="search"&&<><form className="search" onSubmit={search}><input autoFocus value={query} onChange={e=>setQuery(e.target.value)} placeholder="Search everything…"/>
      <select value={mode} onChange={e=>setMode(e.target.value)}><option>hybrid</option><option>keyword</option><option>semantic</option></select>
      <select value={sourceFilter} onChange={e=>setSourceFilter(e.target.value)}><option value="">all sources</option><option>note</option><option>markdown</option><option>pdf</option><option>bookmark</option><option>text</option><option>code</option><option>file</option></select><button>Search</button></form>
      <button className="ghost" onClick={saveSearch} disabled={!query}>Save search + alert</button>
      <div className="results">{hits.map(h=><article key={h.chunk_id}><div><span className="tag">{h.source_type}</span><small>{h.score.toFixed(4)}</small></div><h2>{h.title}</h2>
        <p dangerouslySetInnerHTML={{__html:h.snippet}}/></article>)}</div></>}
    {tab==="documents"&&<><h1>Documents</h1><div className="table">{docs.map(d=><div key={d.id}><strong>{d.title}</strong><span>{d.source_type}</span><span>v{d.version}</span><span className={"status "+d.status}>{d.status}</span>
      <label className="ghost">New version<input hidden type="file" onChange={async e=>{const file=e.target.files?.[0];if(!file)return;try{const body=new FormData();body.append("file",file);body.append("source_type",d.source_type);const next=await call(`/documents/${d.id}/versions`,token,{method:"POST",body});setDocs(docs.map(x=>x.id===d.id?next:x));setMessage(`${d.title} version queued`)}catch(error:any){setMessage(error.message)}}}/></label>
      <button className="ghost" onClick={async()=>{await call(`/documents/${d.id}/reindex`,token,{method:"POST"});setMessage(`${d.title} queued`)}}>Reindex</button>
      <button onClick={async()=>{await call(`/documents/${d.id}`,token,{method:"DELETE"});setDocs(docs.filter(x=>x.id!==d.id))}}>Delete</button></div>)}</div></>}
    {tab==="import"&&<div className="grid"><form className="panel" onSubmit={upload}><h2>Import files</h2><p>PDF, Markdown, text, code, HTML bookmark exports</p><input name="file" type="file" required/><select name="source_type"><option>file</option><option>markdown</option><option>pdf</option><option>bookmark</option><option>code</option></select><button>Upload</button></form>
      <form className="panel" onSubmit={note}><h2>Quick note</h2><input name="title" placeholder="Title" required/><textarea name="content" placeholder="Write a note…" required/><button>Save note</button></form></div>}
    {tab==="alerts"&&<><h1>Saved searches</h1>{saved.map(s=><article key={s.id}><strong>{s.name}</strong><p>{s.query}</p><button className="ghost" onClick={async()=>{await call(`/saved-searches/${s.id}`,token,{method:"DELETE"});setSaved(saved.filter(x=>x.id!==s.id))}}>Delete</button></article>)}
      <h1>Alerts</h1>{alerts.length===0?<p>No matching updates yet.</p>:alerts.map(a=><article key={a.id}><h2>{a.message}</h2><small>{new Date(a.created_at).toLocaleString()}</small>{!a.read&&<button className="ghost" onClick={async()=>{await call(`/alerts/${a.id}/read`,token,{method:"POST"});setAlerts(alerts.map(x=>x.id===a.id?{...x,read:true}:x))}}>Mark read</button>}</article>)}</>}
    {tab==="admin"&&<div className="panel"><h1>Index administration</h1><p>Rebuild re-parses every document and replaces all chunks. Admin role is required.</p>
      <button onClick={()=>call("/admin/rebuild",token,{method:"POST"}).then(x=>setMessage(`${x.queued} documents queued`)).catch(e=>setMessage(e.message))}>Rebuild index</button></div>}
    </section></div></main>;
}
