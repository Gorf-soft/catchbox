/**
 * views/box-view.js — 📦 내 박스 (출처 폴더 목록). 2026-06-02.
 *
 * 한 칸씩(사용자 결정): _평면 출처 목록 먼저_. 갈래A(하위 폴더트리 드릴다운)는 다음 칸.
 *   등록된 출처(받은파일함/나와의채팅/추가폴더) + 박스별 장수 + 연결 여부.
 *   열기 → setLocalFilter({source:id}) + grid / 제거 → removeSource(인덱스만, 원본 불변) /
 *   ＋폴더 추가 → pick_folder + addSource.
 *   기본 소스(받은파일함/나와의채팅)는 제거 버튼 숨김(부팅 시 재등록되므로).
 *
 * 백엔드 신규 0에 가까움 — get_sources/count_items/remove_source/add_source 기존 재사용.
 */

import { apiClient } from "../core/api-client.js";
import { viewRouter } from "../core/view-router.js";
import { setLocalFilter } from "../core/local-adapter.js";

let _container = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function _fmtCount(n) { return (n || 0).toLocaleString("ko-KR") + "장"; }

// 폴더 추가 실패 사유 → 안내 메시지 (중첩 출처 거부 포함).
function _addErrMsg(r) {
  const e = r && r.error;
  if (e === "inside_existing")   return `‘${r.label}’ 박스에 이미 포함된 폴더예요`;
  if (e === "contains_existing") return `이미 추가된 ‘${r.label}’ 를 포함하는 폴더예요`;
  if (e === "not_a_dir")         return "폴더가 아니에요";
  return "폴더 추가 실패";
}

// #cbx-toast 재사용 (local-shell.css 정의, 로컬 모드에만 로드됨).
function _toast(msg) {
  let t = document.getElementById("cbx-toast");
  if (!t) { t = document.createElement("div"); t.id = "cbx-toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), 1600);
}

function _ico(s) {
  if (!s.exists) return "⚠️";
  if (s.isDefault) return (s.label && s.label.indexOf("채팅") >= 0) ? "💬" : "📥";
  return "📁";
}

async function _render() {
  if (!_container) return;
  let data = { sources: [] };
  try { data = await apiClient.getSources(); }
  catch (e) { console.warn("[box] load failed", e); }
  const sources = (data && data.sources) || [];

  const rows = sources.map((s) => {
    const warn = s.exists ? "" : `<span class="cbx-box-warn">연결 안 됨</span>`;
    const removeBtn = s.isDefault
      ? ""
      : `<button class="cbx-box-btn cbx-box-remove" data-id="${s.id}" type="button">제거</button>`;
    return `
      <div class="cbx-box-row${s.exists ? "" : " is-missing"}">
        <div class="cbx-box-ico">${_ico(s)}</div>
        <div class="cbx-box-main">
          <div class="cbx-box-label">${_esc(s.label)}${warn}</div>
          <div class="cbx-box-path">${_esc(s.path)}</div>
        </div>
        <div class="cbx-box-count">${s.exists ? _fmtCount(s.count) : "—"}</div>
        <div class="cbx-box-acts">
          <button class="cbx-box-btn cbx-box-open" data-id="${s.id}" type="button">열기</button>
          ${removeBtn}
        </div>
      </div>`;
  }).join("");

  _container.innerHTML = `
    <div class="cbx-box-view">
      <div class="cbx-box-head">
        <h2 class="cbx-box-title">📦 내 박스</h2>
        <button class="cbx-box-add" id="cbx-box-add" type="button">＋ 폴더 추가</button>
      </div>
      <div class="cbx-box-list">${rows || `<div class="cbx-box-empty">등록된 출처가 없어요.<br>＋ 폴더 추가로 시작해 보세요.</div>`}</div>
      <div class="cbx-box-foot">제거해도 원본 파일은 그대로예요 — 목록(인덱스)에서만 빠집니다.</div>
    </div>`;

  _bind();
}

function _bind() {
  if (!_container) return;

  _container.querySelectorAll(".cbx-box-open").forEach((b) => {
    b.addEventListener("click", async () => {
      const id = Number(b.dataset.id);
      setLocalFilter({ source: id, type: null });   // 해당 박스 전체 타입
      document.body.dataset.hubView = "";
      await viewRouter.switch("grid");
      window.scrollTo({ top: 0 });
    });
  });

  _container.querySelectorAll(".cbx-box-remove").forEach((b) => {
    b.addEventListener("click", async () => {
      const id = Number(b.dataset.id);
      if (!confirm("이 출처를 목록에서 제거할까요?\n원본 파일은 그대로예요 (목록에서만 빠집니다).")) return;
      try {
        const r = await apiClient.removeSource(id);
        _toast(r && r.ok ? "출처를 제거했어요 (원본 그대로)" : "제거 실패");
      } catch (e) { console.warn("[box] remove failed", e); _toast("제거 실패"); }
      _render();
    });
  });

  const addBtn = _container.querySelector("#cbx-box-add");
  if (addBtn) addBtn.addEventListener("click", async () => {
    if (!(window.pywebview && window.pywebview.api && window.pywebview.api.pick_folder)) {
      _toast("폴더 선택은 앱에서만 돼요"); return;
    }
    let path = null;
    try { path = await window.pywebview.api.pick_folder("출처 폴더 선택"); }
    catch (e) { console.warn("[box] pick_folder failed", e); }
    if (!path) return;   // 취소
    _toast("폴더 추가 중…");
    try {
      const r = await apiClient.addSource(path);
      _toast(r && r.ok ? `‘${r.label}’ 추가됨 (${r.scanned}장)` : _addErrMsg(r));
    } catch (e) { console.warn("[box] addSource failed", e); _toast("폴더 추가 실패"); }
    _render();   // 목록 갱신 (새 박스 등장)
  });
}

export const boxView = {
  mount(container) { _container = container; _render(); },
  unmount() { if (_container) { _container.innerHTML = ""; _container = null; } },
};
