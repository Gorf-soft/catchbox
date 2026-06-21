/**
 * views/music-library-view.js — 🎵 음악 라이브러리 (hub 내부, 폴더=재생목록 기준).
 *
 * 폴더(yt-dlp 정리 폴더 = 싸이월드/일본라이브 …)를 앨범 카드처럼 그리드로,
 * 선택하면 우측에 트랙목록 + 전체재생/셔플. 재생 = 별도 플레이어 창(playreq + open).
 * 하단 고정 바 없음(설계 원칙). 폴더 추가 = 내 박스 출처 등록(addSource).
 */
import { apiClient } from "../core/api-client.js";

let _container = null, _state = null;
let _all = [];            // 전체 오디오 [{id, filename, folder, folderKey, duration}]
let _folders = [];        // [{key, label, items, dur}]
let _sel = null;          // 선택 폴더 key
let _selSong = null;      // 선택 곡 id (곡 탭에서 메타 패널)
let _selArtist = null;    // 선택 아티스트 key (아티스트 탭에서 곡 패널)
let _artists = [];        // [{key, label, items, dur}]
const _songMeta = {};     // id → /audio-meta 캐시(앨범/날짜 등 보강)
let _tab = "folder";      // folder | song | artist
let _q = "";
let _chipTimer = null;

function _esc(s){ return String(s ?? "").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function _fmtDur(t){ t=Math.max(0,Math.floor(+t||0)); const m=Math.floor(t/60),s=t%60; return m+":"+String(s).padStart(2,"0"); }
function _fmtLong(t){ t=Math.max(0,Math.floor(+t||0)); const h=Math.floor(t/3600),m=Math.floor((t%3600)/60); return h?`${h}시간 ${m}분`:`${m}분`; }
// yt-dlp 파일명 → 보기 좋은 제목(불필요 문구 제거). best-effort.
function _clean(fn){
  let t=String(fn||"").replace(/\.[^.]+$/,"").replace(/^\s*\d{1,4}[_.\-]\s*/,"");
  t=t.replace(/\[[^\]]*\]/g," ");
  t=t.replace(/\((?:[^)]*?)(?:official|video|audio|lyric[s]?|m\/?v|remaster|teaser|performance|live|ver\.?|version|hd|4k|1080p|720p)(?:[^)]*?)\)/gi," ");
  t=t.replace(/\b(official\s*(music\s*)?video|official\s*audio|music\s*video|lyric[s]?\s*video|m\/?v|hd|4k|1080p|720p|remaster(ed)?|audio)\b/gi," ");
  t=t.replace(/\s{2,}/g," ").trim().replace(/^[-\s]+|[-\s]+$/g,"");
  return t || String(fn||"").replace(/\.[^.]+$/,"");
}
// 표시 제목 = 메타 제목 우선(없으면 파일명), 둘 다 불필요 문구 정리.
function _disp(it){ return _clean((it && (it.title || it.filename)) || ""); }
// 🆕 2026-06-21 앨범아트 폴백 — 아트 없으면 _시커먼 사각형_ 대신 음표 + 제목(한두 글자라도) 보이게.
//   커버 맨 뒤(z-index:0)에 깔고, 아트 img 가 로드되면 그 위(z-index:1)를 덮음. 실패(onerror=opacity:0)면 폴백이 비침.
const _NOTE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>';
function _coverFb(label){ return `<div class="ml-cover-fb">${_NOTE_SVG}<span class="ml-fb-t">${_esc(label||"")}</span></div>`; }
// 파일명(확장자만 제거) — 곡 탭 첫 줄. 검색이 무엇에 걸렸는지 보이도록 원본 유지.
function _stripExt(fn){ return String(fn||"").replace(/\.[^.]+$/,""); }
// 곡이 검색어에 매칭? 파일명/메타 곡명/가수 모두 대상.
function _songMatch(it,q){ if(!q) return true;
  return (it.filename||"").toLowerCase().includes(q)
      || (it.title||"").toLowerCase().includes(q)
      || (it.artist||"").toLowerCase().includes(q); }
function _toast(msg){ let t=document.getElementById("cbx-toast"); if(!t){t=document.createElement("div");t.id="cbx-toast";document.body.appendChild(t);} t.textContent=msg; t.style.top="";t.style.bottom=""; t.classList.add("show"); clearTimeout(t._timer); t._timer=setTimeout(()=>t.classList.remove("show"),1700); }

// ⋯ 케밥 버튼 + 컨텍스트 메뉴 (삭제함으로 보내기)
const _KEBAB = '<svg viewBox="0 0 24 24"><path d="M12 8a2 2 0 100-4 2 2 0 000 4zm0 2a2 2 0 100 4 2 2 0 000-4zm0 6a2 2 0 100 4 2 2 0 000-4z"/></svg>';
function _moreBtn(extraClass){ return `<button class="ml-more${extraClass?" "+extraClass:""}" type="button" title="메뉴">${_KEBAB}</button>`; }
let _ctxEl=null;
function _closeCtx(){ if(_ctxEl){ _ctxEl.remove(); _ctxEl=null; } }
function _openCtx(anchor, items){
  _closeCtx();
  const m=document.createElement("div"); m.className="ml-ctx";
  items.forEach(it=>{ const b=document.createElement("button"); if(it.danger) b.className="danger"; b.textContent=it.label; b.onclick=()=>{ _closeCtx(); it.fn(); }; m.appendChild(b); });
  document.body.appendChild(m);
  const r=anchor.getBoundingClientRect();
  m.style.visibility="hidden"; m.style.left="0"; m.style.top="0";
  const mw=m.offsetWidth, mh=m.offsetHeight;
  let left=Math.min(r.left, window.innerWidth-mw-8); let top=r.bottom+4;
  if(top+mh>window.innerHeight-8) top=r.top-mh-4;
  m.style.left=Math.max(8,left)+"px"; m.style.top=Math.max(8,top)+"px"; m.style.visibility="";
  _ctxEl=m;
  setTimeout(()=>window.addEventListener("click",_closeCtx,{once:true}),0);
}

// 🗑 선택 곡들을 삭제함으로 (bulk-hidden=true). 원본 음원 파일 0 영향, 30일 보관·복원 가능.
async function _trashIds(ids, label){
  ids=(ids||[]).map(Number).filter(Boolean);
  if(!ids.length) return;
  const go=async()=>{
    try{
      const r=await apiClient.bulkSetHidden(ids, true);
      const n=(r&&r.count)||ids.length;
      _toast(`삭제함으로 옮겼어요 · ${n}곡 (30일 보관)`);
      try{ window.cbxInvalidateGridCache&&window.cbxInvalidateGridCache(); }catch(_){}
      try{ window.cbxRefreshStorage&&window.cbxRefreshStorage(); }catch(_){}
      await _load(); _render(); _pollChip();
    }catch(e){ _toast("삭제 실패"); }
  };
  const body=ids.length>1 ? `${_esc(label)} · ${ids.length}곡을 삭제함으로 이동합니다.<br>30일간 보관되며 언제든 복구할 수 있어요. (원본 음원 파일은 그대로)`
                          : `‘${_esc(label)}’ 을(를) 삭제함으로 이동합니다.<br>30일간 보관되며 언제든 복구할 수 있어요. (원본 음원 파일은 그대로)`;
  if(window.cbxConfirm) window.cbxConfirm({ title:"삭제함으로 옮길까요?", body, okLabel:"삭제함으로 이동", danger:true, onOk:go });
  else { if(confirm("삭제함으로 옮길까요? (30일 보관·복구 가능)")) go(); }
}
// 곡목 hover = 전광판(긴 제목 끝까지 스크롤 후 떠나면 복귀).
function _mq(row){
  const wrap=row.querySelector(".ml-t-name"); if(!wrap) return;
  const inner=wrap.querySelector(".mq"); if(!inner) return;
  row.addEventListener("mouseenter",()=>{ const o=inner.scrollWidth-wrap.clientWidth;
    if(o>4){ inner.style.transition=`transform ${Math.max(1.6,o/45)}s linear`; inner.style.transform=`translateX(${-o}px)`; } });
  row.addEventListener("mouseleave",()=>{ inner.style.transition="transform .3s ease"; inner.style.transform="translateX(0)"; });
}

async function _load(){
  let r=null; try{ r=await (await fetch("/api/main/audio-list")).json(); }catch(e){}
  _all=(r&&r.items)||[];
  const map=new Map();
  for(const it of _all){ const k=it.folderKey||""; if(!map.has(k)) map.set(k,{key:k,label:it.folder||"음악",items:[],dur:0}); const g=map.get(k); g.items.push(it); g.dur+=(it.duration||0); }
  _folders=[...map.values()];
  _folders.forEach(g=>g.items.sort((a,b)=>(a.filename||"").localeCompare(b.filename||"","ko")));
  _folders.sort((a,b)=>a.label.localeCompare(b.label,"ko"));
  _buildArtists();
}

// 아티스트 그룹핑 — 정규화(대소문자·공백)만 해서 같은 가수 합침. 태그 없으면 '아티스트 미상'.
function _normArtist(a){ return String(a||"").toLowerCase().replace(/\s+/g," ").trim(); }
function _buildArtists(){
  const map=new Map();
  for(const it of _all){
    const raw=(it.artist||"").trim();
    const key=raw?_normArtist(raw):"__none__";
    if(!map.has(key)) map.set(key,{key,items:[],names:{}});
    const g=map.get(key); g.items.push(it);
    if(raw) g.names[raw]=(g.names[raw]||0)+1;
  }
  _artists=[...map.values()].map(g=>{
    let label="아티스트 미상";
    const ents=Object.entries(g.names);
    if(ents.length){ ents.sort((a,b)=>b[1]-a[1]); label=ents[0][0]; }  // 대표 표기 = 최빈
    g.items.sort((a,b)=>(a.filename||"").localeCompare(b.filename||"","ko"));
    return {key:g.key,label,items:g.items,dur:g.items.reduce((s,it)=>s+(it.duration||0),0)};
  });
  _artists.sort((a,b)=>{
    if(a.key==="__none__") return 1; if(b.key==="__none__") return -1;  // 미상 맨 끝
    return b.items.length-a.items.length || a.label.localeCompare(b.label,"ko");
  });
}

function _render(){
  if(!_container) return;
  const tabs=[["folder","앨범"],["song","곡"],["artist","아티스트"]]
    .map(([id,l])=>`<button class="ml-tab${_tab===id?" on":""}" data-tab="${id}">${l}</button>`).join("");
  _container.innerHTML = `
    <div class="ml-view">
      <div class="ml-head">
        <div class="ml-tabs">${tabs}</div>
        <input class="ml-search" type="search" placeholder="곡·가수 검색" value="${_esc(_q)}">
        <button class="ml-add" type="button">＋ 앨범 추가</button>
      </div>
      <div class="ml-body">
        <div class="ml-main" id="mlMain"></div>
        <div class="ml-detail" id="mlDetail"></div>
      </div>
    </div>
    <div class="ml-chip" id="mlChip" style="display:none">▸ 현재 재생 중 · 플레이어 열기</div>`;
  _renderMain();
  _renderDetail();
  _bind();
}

function _renderMain(){
  const main=_container.querySelector("#mlMain"); if(!main) return;
  if(!_all.length){ main.innerHTML=`<div class="ml-empty">음악이 없어요.<br>＋ 앨범 추가로 음악 폴더를 등록하세요.</div>`; return; }
  const q=_q.trim().toLowerCase();
  if(_tab==="folder"){
    const list=_folders.filter(g=>!q||g.label.toLowerCase().includes(q)||g.items.some(it=>_songMatch(it,q)));
    main.innerHTML = list.length ? `<div class="ml-grid">` + list.map(g=>{
      const cover=g.items[0]?`/api/main/albumart?id=${g.items[0].id}`:"";
      return `<div class="ml-card${_sel===g.key?" sel":""}" data-key="${_esc(g.key)}">
        <button class="ml-more ml-card-more" type="button" data-malbum="${_esc(g.key)}" title="메뉴">${_KEBAB}</button>
        <div class="ml-cover">${_coverFb(g.label)}<img loading="lazy" src="${cover}" onerror="this.style.opacity=0">
          <span class="ml-count">♪ ${g.items.length}곡</span>
          <button class="ml-play-fab" data-pf="${_esc(g.key)}" aria-label="재생"><svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg></button></div>
        <div class="ml-card-name" title="${_esc(g.label)}">${_esc(g.label)}</div>
      </div>`; }).join("") + `</div>` : `<div class="ml-empty">검색 결과가 없어요.</div>`;
    main.querySelectorAll(".ml-card").forEach(c=>c.addEventListener("click",()=>{ _sel=c.dataset.key; _selSong=null; _selArtist=null; _renderMain(); _renderDetail(); }));
    main.querySelectorAll(".ml-play-fab[data-pf]").forEach(b=>b.addEventListener("click",e=>{ e.stopPropagation(); _play({folderKey:b.dataset.pf}); }));
    main.querySelectorAll(".ml-card-more").forEach(b=>b.addEventListener("click",e=>{ e.stopPropagation();
      const g=_folders.find(x=>x.key===b.dataset.malbum); if(!g) return;
      _openCtx(b,[{label:`이 앨범 삭제함으로 (${g.items.length}곡)`,danger:true,fn:()=>_trashIds(g.items.map(it=>it.id), g.label)}]);
    }));
  } else if(_tab==="song"){
    const list=_all.filter(it=>_songMatch(it,q))
      .sort((a,b)=>(a.filename||"").localeCompare(b.filename||"","ko"));
    main.innerHTML = list.length ? `<div class="ml-songs">` + list.map(it=>{
      const meta=[it.title,it.artist].filter(Boolean).join(" · ");
      return `<div class="ml-song${String(_selSong)===String(it.id)?" sel":""}" data-id="${it.id}">
        <img class="ml-song-art" loading="lazy" src="/api/main/albumart?id=${it.id}" onerror="this.style.visibility='hidden'">
        <div class="ml-song-mid">
          <div class="ml-song-name">${_esc(_stripExt(it.filename))}</div>
          ${meta?`<div class="ml-song-sub">${_esc(meta)}</div>`:""}
        </div>
        <span class="ml-song-dur">${it.duration?_fmtDur(it.duration):""}</span>
        <button class="ml-more" type="button" data-msong="${it.id}" title="메뉴">${_KEBAB}</button>
      </div>`;}).join("") + `</div>` : `<div class="ml-empty">검색 결과가 없어요.</div>`;
    main.querySelectorAll(".ml-song").forEach(s=>s.addEventListener("click",()=>_showSong(Number(s.dataset.id))));
    main.querySelectorAll(".ml-song .ml-more").forEach(b=>b.addEventListener("click",e=>{ e.stopPropagation();
      const id=Number(b.dataset.msong); const it=_all.find(x=>Number(x.id)===id);
      _openCtx(b,[{label:"삭제함으로 보내기",danger:true,fn:()=>_trashIds([id], it?_disp(it):"곡")}]);
    }));
  } else {
    // 아티스트 = 원형 카드 그리드. 정규화 그룹, 미상 포함, 곡수 많은 순.
    const list=_artists.filter(g=>!q||g.label.toLowerCase().includes(q)||g.items.some(it=>_songMatch(it,q)));
    main.innerHTML = list.length ? `<div class="ml-grid">` + list.map(g=>{
      const cover=g.items[0]?`/api/main/albumart?id=${g.items[0].id}`:"";
      return `<div class="ml-card ml-card-artist${_selArtist===g.key?" sel":""}" data-akey="${_esc(g.key)}">
        <div class="ml-cover ml-cover-round">${_coverFb(g.label)}<img loading="lazy" src="${cover}" onerror="this.style.opacity=0">
          <button class="ml-play-fab" data-pa="${_esc(g.key)}" aria-label="재생"><svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg></button></div>
        <div class="ml-card-name" title="${_esc(g.label)}">${_esc(g.label)}</div>
        <div class="ml-card-sub">${g.items.length}곡</div>
      </div>`;}).join("") + `</div>` : `<div class="ml-empty">검색 결과가 없어요.</div>`;
    main.querySelectorAll(".ml-card-artist").forEach(c=>c.addEventListener("click",()=>{ _selArtist=c.dataset.akey; _sel=null; _selSong=null; _renderMain(); _renderDetail(); }));
    main.querySelectorAll(".ml-play-fab[data-pa]").forEach(b=>b.addEventListener("click",e=>{ e.stopPropagation(); const g=_artists.find(x=>x.key===b.dataset.pa); if(g) _artistPlay(g,null,false); }));
  }
}

function _renderDetail(){
  const d=_container.querySelector("#mlDetail"); if(!d) return;
  if(_selSong!=null){ _renderSongDetail(d); return; }
  if(_selArtist!=null){ _renderArtistDetail(d); return; }
  const g=_folders.find(x=>x.key===_sel);
  if(!g){ d.innerHTML=`<div class="ml-d-empty">폴더나 곡을 선택하면<br>정보가 보여요.</div>`; d.classList.remove("on"); return; }
  d.classList.add("on");
  // 유튜브 뮤직식: 헤더 + 곡별 썸네일 번호 목록.
  const tracks=g.items.map((it,i)=>`
    <div class="ml-t" data-id="${it.id}">
      <img class="ml-t-art" loading="lazy" src="/api/main/albumart?id=${it.id}" onerror="this.style.visibility='hidden'">
      <div class="ml-t-mid">
        <div class="ml-t-name2" title="${_esc(_disp(it))}">${_esc(_disp(it))}</div>
        ${it.artist?`<div class="ml-t-artist">${_esc(it.artist)}</div>`:""}
      </div>
      <button class="ml-more" type="button" data-mtrack="${it.id}" title="메뉴">${_KEBAB}</button>
    </div>`).join("");
  d.innerHTML = `
    <div class="ml-d-head">
      <div class="ml-d-htitle" title="${_esc(g.label)}">${_esc(g.label)}</div>
      <button class="ml-d-close" type="button" aria-label="닫기">×</button>
    </div>
    <div class="ml-d-sub">${g.items.length}곡 · ${_fmtLong(g.dur)}</div>
    <div class="ml-d-acts">
      <button class="ml-play-all" type="button"><svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>전체 재생</button>
      <button class="ml-shuffle" type="button"><svg viewBox="0 0 24 24"><path d="M10.6 8.7L6.4 4.5 5 5.9l4.2 4.2 1.4-1.4zM17 4l2.5 2.5L17 9V7h-2.3c-1 0-1.9.5-2.5 1.3L5 18.6c-.6.8-1.5 1.3-2.5 1.3H1v-2h1.5c.3 0 .6-.2.8-.4l7.2-10.3C11.6 5.2 13.1 4 14.7 4H17V4zm0 13v-2h-2.3c-.3 0-.6-.2-.8-.4l-2-2.9-1.2 1.7 1.6 2.3c.6.8 1.5 1.3 2.5 1.3H17v2l2.5-2.5L17 13z"/></svg>셔플 재생</button>
    </div>
    <div class="ml-tracks">${tracks}</div>`;
  d.querySelector(".ml-d-close").addEventListener("click",()=>{ _sel=null; _renderMain(); _renderDetail(); });
  d.querySelector(".ml-play-all").addEventListener("click",()=>_play({folderKey:_sel}));
  d.querySelector(".ml-shuffle").addEventListener("click",()=>_play({folderKey:_sel,shuffle:true}));
  d.querySelectorAll(".ml-t").forEach(t=> t.addEventListener("click",(e)=>{ if(e.target.closest(".ml-more"))return; _play({id:Number(t.dataset.id)}); }));
  d.querySelectorAll(".ml-t .ml-more").forEach(b=>b.addEventListener("click",e=>{ e.stopPropagation();
    const id=Number(b.dataset.mtrack); const it=_all.find(x=>String(x.id)===String(id));
    _openCtx(b,[{label:"삭제함으로 보내기",danger:true,fn:()=>_trashIds([id], it?_disp(it):"곡")}]);
  }));
}

// 곡 탭에서 곡 클릭 → 폴더 패널과 같은 사이드창에 메타정보(앨범아트/곡명/가수/앨범/길이/폴더/파일명) + 재생.
function _showSong(id){
  _selSong=id; _sel=null; _selArtist=null;
  _renderMain(); _renderDetail();
  if(!_songMeta[id]){
    fetch(`/api/main/audio-meta?id=${id}`).then(r=>r.json()).then(m=>{
      if(m&&m.ok){ _songMeta[id]=m; if(String(_selSong)===String(id)) _renderDetail(); }
    }).catch(()=>{});
  }
}
function _metaRow(label,val){ return val?`<div class="ml-sd-row"><span class="ml-sd-k">${_esc(label)}</span><span class="ml-sd-v">${_esc(val)}</span></div>`:""; }
function _renderSongDetail(d){
  const it=_all.find(x=>String(x.id)===String(_selSong));
  if(!it){ d.classList.remove("on"); d.innerHTML=""; return; }
  d.classList.add("on");
  const m=_songMeta[_selSong]||{};
  const title=it.title||m.title||_disp(it);
  const artist=it.artist||m.artist||"";
  d.innerHTML = `
    <div class="ml-d-head">
      <div class="ml-d-htitle" title="${_esc(title)}">${_esc(title)}</div>
      <button class="ml-d-close" type="button" aria-label="닫기">×</button>
    </div>
    <div class="ml-sd">
      <img class="ml-sd-art" src="/api/main/albumart?id=${it.id}" onerror="this.style.visibility='hidden'">
      <div class="ml-sd-title" title="${_esc(title)}">${_esc(title)}</div>
      ${artist?`<div class="ml-sd-artist">${_esc(artist)}</div>`:""}
      <button class="ml-sd-play" type="button"><svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>재생</button>
      <div class="ml-sd-meta">
        ${_metaRow("곡명", title)}
        ${_metaRow("아티스트", artist)}
        ${_metaRow("앨범", m.album)}
        ${_metaRow("길이", it.duration?_fmtDur(it.duration):"")}
        ${_metaRow("폴더", it.folder)}
        ${_metaRow("파일명", it.filename)}
      </div>
    </div>`;
  d.querySelector(".ml-d-close").addEventListener("click",()=>{ _selSong=null; _renderMain(); _renderDetail(); });
  d.querySelector(".ml-sd-play").addEventListener("click",()=>_play({id:it.id}));
}

// 아티스트 전체/곡 재생 = 그 아티스트의 곡들로 큐 구성(폴더 경계 넘김). startId 있으면 그 곡부터.
function _artistPlay(g, startId, shuffle){
  let ids=g.items.map(it=>it.id);
  if(startId!=null && !shuffle){ const i=ids.indexOf(startId); if(i>0) ids=ids.slice(i).concat(ids.slice(0,i)); }
  _play({ids, shuffle:!!shuffle, label:g.label});
}
function _renderArtistDetail(d){
  const g=_artists.find(x=>x.key===_selArtist);
  if(!g){ d.classList.remove("on"); d.innerHTML=""; return; }
  d.classList.add("on");
  // 곡 = 폴더 경계 넘어 모음. 부제 = 어느 폴더(재생목록) 곡인지.
  const tracks=g.items.map(it=>`
    <div class="ml-t" data-id="${it.id}">
      <img class="ml-t-art" loading="lazy" src="/api/main/albumart?id=${it.id}" onerror="this.style.visibility='hidden'">
      <div class="ml-t-mid">
        <div class="ml-t-name2" title="${_esc(_disp(it))}">${_esc(_disp(it))}</div>
        ${it.folder?`<div class="ml-t-artist">${_esc(it.folder)}</div>`:""}
      </div>
      <button class="ml-more" type="button" data-mtrack="${it.id}" title="메뉴">${_KEBAB}</button>
    </div>`).join("");
  d.innerHTML = `
    <div class="ml-d-head">
      <div class="ml-d-htitle" title="${_esc(g.label)}">${_esc(g.label)}</div>
      <button class="ml-d-close" type="button" aria-label="닫기">×</button>
    </div>
    <div class="ml-d-sub">${g.items.length}곡 · ${_fmtLong(g.dur)}</div>
    <div class="ml-d-acts">
      <button class="ml-play-all" type="button"><svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>전체 재생</button>
      <button class="ml-shuffle" type="button"><svg viewBox="0 0 24 24"><path d="M10.6 8.7L6.4 4.5 5 5.9l4.2 4.2 1.4-1.4zM17 4l2.5 2.5L17 9V7h-2.3c-1 0-1.9.5-2.5 1.3L5 18.6c-.6.8-1.5 1.3-2.5 1.3H1v-2h1.5c.3 0 .6-.2.8-.4l7.2-10.3C11.6 5.2 13.1 4 14.7 4H17V4zm0 13v-2h-2.3c-.3 0-.6-.2-.8-.4l-2-2.9-1.2 1.7 1.6 2.3c.6.8 1.5 1.3 2.5 1.3H17v2l2.5-2.5L17 13z"/></svg>셔플 재생</button>
    </div>
    <div class="ml-tracks">${tracks}</div>`;
  d.querySelector(".ml-d-close").addEventListener("click",()=>{ _selArtist=null; _renderMain(); _renderDetail(); });
  d.querySelector(".ml-play-all").addEventListener("click",()=>_artistPlay(g,null,false));
  d.querySelector(".ml-shuffle").addEventListener("click",()=>_artistPlay(g,null,true));
  d.querySelectorAll(".ml-t").forEach(t=> t.addEventListener("click",(e)=>{ if(e.target.closest(".ml-more"))return; _artistPlay(g,Number(t.dataset.id),false); }));
  d.querySelectorAll(".ml-t .ml-more").forEach(b=>b.addEventListener("click",e=>{ e.stopPropagation();
    const id=Number(b.dataset.mtrack); const it=_all.find(x=>String(x.id)===String(id));
    _openCtx(b,[{label:"삭제함으로 보내기",danger:true,fn:()=>_trashIds([id], it?_disp(it):"곡")}]);
  }));
}

function _bind(){
  const root=_container;
  root.querySelector(".ml-search").addEventListener("input",e=>{
    _q=e.target.value;
    // 검색하면 기본 결과 = 곡 탭(파일명/곡명/가수 매칭). 포커스 유지 위해 탭 하이라이트만 갱신.
    if(_q.trim() && _tab!=="song"){ _tab="song"; root.querySelectorAll(".ml-tab").forEach(b=>b.classList.toggle("on",b.dataset.tab==="song")); }
    _renderMain();
  });
  root.querySelectorAll(".ml-tab").forEach(b=>b.addEventListener("click",()=>{ _tab=b.dataset.tab; _selSong=null; _selArtist=null; _render(); }));
  root.querySelector(".ml-add").addEventListener("click",_addFolder);
  root.querySelector("#mlChip").addEventListener("click",_openWindow);
}

function _openWindow(){
  try{
    if(window.pywebview&&window.pywebview.api&&window.pywebview.api.open_music_window) window.pywebview.api.open_music_window();
    else window.open("/music","cbxMusic","width=440,height=760");
  }catch(e){ _toast("플레이어 창을 열 수 없어요"); }
}

async function _play(req){
  try{ await fetch("/api/main/audio-playreq",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(req)}); }catch(e){}
  _openWindow();
}

async function _addFolder(){
  let path=null;
  try{ if(window.pywebview&&window.pywebview.api&&window.pywebview.api.pick_folder) path=await window.pywebview.api.pick_folder("음악 폴더 선택"); }
  catch(e){}
  if(!path){ return; }
  _toast("폴더 추가 중…");
  try{
    const r=await apiClient.addSource(path);
    if(r&&r.ok){ _toast("폴더 추가됨 · 스캔 중"); setTimeout(async()=>{ await _load(); _render(); _pollChip(); },1500); }
    else _toast("폴더 추가 실패");
  }catch(e){ _toast("폴더 추가 실패"); }
}

async function _pollChip(){
  const chip=_container&&_container.querySelector("#mlChip"); if(!chip) return;
  let s=null; try{ s=await (await fetch("/api/main/audio-state")).json(); }catch(e){}
  chip.style.display=(s&&s.ok&&s.duration>0)?"":"none";
}

export const musicLibraryView = {
  async mount(container, state){
    _container=container; _state=state; _sel=null; _selSong=null; _selArtist=null; _tab="folder"; _q="";
    _container.innerHTML=`<div class="ml-view"><div class="ml-empty">불러오는 중…</div></div>`;
    await _load();
    _render();
    _pollChip();
    _chipTimer=setInterval(_pollChip,2000);
  },
  unmount(){
    if(_chipTimer){ clearInterval(_chipTimer); _chipTimer=null; }
    if(_container){ _container.innerHTML=""; _container=null; }
    _state=null; _all=[]; _folders=[]; _sel=null;
  },
};
