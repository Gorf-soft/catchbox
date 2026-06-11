/**
 * core/share-cart.js — 공유박스 "담기 장바구니". 2026-06-02 (칸2).
 *
 * 둘러보는 어느 화면(사진/문서/내박스)에서든 ＋담기 → 여기 모임.
 *   화면 넘나들어도 유지(localStorage). 다 담으면 하단 바에서 "공유박스 만들기".
 *   id 는 _문자열_ (어댑터가 String(item_id) 로 통일 — DOM dataset 비교 일관).
 */

const KEY = "cbx_share_cart";
let _ids = [];
let _subs = [];
let _mode = false;   // 담기(선택) 모드 — _세션 한정_(영속 X). 켜지면 썸네일 클릭=토글.

function _load() {
  try { _ids = JSON.parse(localStorage.getItem(KEY) || "[]"); }
  catch (_) { _ids = []; }
  if (!Array.isArray(_ids)) _ids = [];
}
function _save() {
  try { localStorage.setItem(KEY, JSON.stringify(_ids)); } catch (_) {}
  _notify();
}
function _notify() {
  _subs.forEach(cb => { try { cb(_ids.slice(), _mode); } catch (_) {} });
}
_load();

export const shareCart = {
  has(id) { return _ids.includes(String(id)); },
  add(id) {
    id = String(id);
    if (!_ids.includes(id)) { _ids.push(id); _save(); }
  },
  remove(id) {
    id = String(id);
    const i = _ids.indexOf(id);
    if (i >= 0) {
      _ids.splice(i, 1);
      if (_ids.length === 0) _mode = false;   // 🔴 마지막 선택 해제 = 선택모드 종료(='선택 해제' 버튼과 동일) → 무한선택 버그 방지
      _save();
    }
  },
  toggle(id) { this.has(id) ? this.remove(id) : this.add(id); return this.has(id); },
  // 🔴 2026-06-12: 일괄 담기/해제 — 날짜 전체선택(900장+) 시 add() 낱개(매번 _save) = O(N²)·20초.
  //   Set 멤버십 + _save·_notify _딱 한 번_ → 즉시. (낱개 add 는 _notify 안 해서 일괄 UI 갱신도 누락됐음.)
  addMany(ids) {
    if (!ids || !ids.length) return;
    const have = new Set(_ids);
    let changed = false;
    for (const raw of ids) {
      const id = String(raw);
      if (!have.has(id)) { have.add(id); _ids.push(id); changed = true; }
    }
    if (changed) { _save(); _notify(); }
  },
  removeMany(ids) {
    if (!ids || !ids.length) return;
    const rm = new Set(ids.map(String));
    const before = _ids.length;
    _ids = _ids.filter(id => !rm.has(id));
    if (_ids.length !== before) {
      if (_ids.length === 0) _mode = false;
      _save(); _notify();
    }
  },
  clear() { _mode = false; if (_ids.length) { _ids = []; _save(); } else { _notify(); } },
  ids() { return _ids.slice(); },
  count() { return _ids.length; },
  // 담기(선택) 모드 — 켜지면 썸네일 클릭=담기 토글, 끄면 클릭=풀스크린.
  mode() { return _mode; },
  setMode(on) { on = !!on; if (on !== _mode) { _mode = on; _notify(); } },
  /** 구독 — 즉시 1회 호출 + 변경 시. 해제 함수 반환. */
  subscribe(cb) {
    _subs.push(cb);
    try { cb(_ids.slice()); } catch (_) {}
    return () => { _subs = _subs.filter(x => x !== cb); };
  },
};
