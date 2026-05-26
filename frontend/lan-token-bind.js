/**
 * Phase 6-U50 (2026-05-26): LAN Token Gate (옵션 1B) — 폰 클라이언트 측 bind.
 *
 * 동작:
 *   1. 진입 URL 의 ?u={32hex} → localStorage 에 저장
 *   2. window.fetch wrapping → 같은 origin 호출에 ?u= 자동 부착 + X-CatchBox-Lan-Token header
 *   3. window.WebSocket wrapping → 생성자 URL 에 ?u= 자동 부착
 *
 * 사용:
 *   <head> 또는 <script> 중 _가장 먼저_ 로드. uploader.js / mobile.js / phone-send.js
 *   는 이 wrapper 가 적용된 후 fetch/WS 호출하므로 token 자동 동봉됨.
 *
 * 폰 = 평생 1번 QR 스캔. 카페·사무실 공용 Wi-Fi 안전.
 */
(function _bindLanToken(){
  try {
    var LK = "catchbox_lan_token";
    var qs = new URLSearchParams(location.search);
    var fromUrl = (qs.get("u") || "").trim();
    if (fromUrl) {
      try { localStorage.setItem(LK, fromUrl); } catch(_){}
    }
    var saved = "";
    try { saved = localStorage.getItem(LK) || ""; } catch(_){}
    window.__cbxLanToken = saved || fromUrl || "";

    var _origFetch = window.fetch;
    window.fetch = function(input, init){
      try {
        var u = window.__cbxLanToken;
        if (u) {
          if (typeof input === "string" || input instanceof URL) {
            var urlStr = String(input);
            var isAbsolute = /^https?:\/\//i.test(urlStr);
            var sameOrigin = !isAbsolute || urlStr.indexOf(location.origin) === 0;
            if (sameOrigin && urlStr.indexOf("u=") === -1) {
              var sep = urlStr.indexOf("?") >= 0 ? "&" : "?";
              input = urlStr + sep + "u=" + encodeURIComponent(u);
            }
          }
          init = init || {};
          init.headers = init.headers || {};
          if (init.headers instanceof Headers) {
            if (!init.headers.has("X-CatchBox-Lan-Token")) {
              init.headers.set("X-CatchBox-Lan-Token", u);
            }
          } else {
            if (!init.headers["X-CatchBox-Lan-Token"]) {
              init.headers["X-CatchBox-Lan-Token"] = u;
            }
          }
        }
      } catch(_){}
      return _origFetch.call(this, input, init);
    };

    var _OrigWS = window.WebSocket;
    function WrappedWS(url, protocols){
      try {
        var u = window.__cbxLanToken;
        if (u && typeof url === "string" && url.indexOf("u=") === -1) {
          var sep = url.indexOf("?") >= 0 ? "&" : "?";
          url = url + sep + "u=" + encodeURIComponent(u);
        }
      } catch(_){}
      return protocols !== undefined ? new _OrigWS(url, protocols) : new _OrigWS(url);
    }
    WrappedWS.prototype = _OrigWS.prototype;
    WrappedWS.CONNECTING = _OrigWS.CONNECTING;
    WrappedWS.OPEN       = _OrigWS.OPEN;
    WrappedWS.CLOSING    = _OrigWS.CLOSING;
    WrappedWS.CLOSED     = _OrigWS.CLOSED;
    window.WebSocket = WrappedWS;
  } catch(e) {
    console.warn("[lan-token-bind] failed:", e);
  }
})();
