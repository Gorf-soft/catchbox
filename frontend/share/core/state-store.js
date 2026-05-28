/**
 * core/state-store.js — Phase C-1+ 구현.
 * 단일 진실의 원천. pub/sub 패턴.
 * INTERFACES.md §2 참고.
 */

const _state = {
  // 환경
  env: null,
  // 폴더 메타
  token: "", key: "",
  folderName: "", dateRange: "",
  allowUpload: false, hasPassword: false, requireOtp: false,
  photoCount: 0, videoCount: 0, totalBytes: 0,
  coverPhotoId: "", coverPath: "",
  // 데이터
  photos: [],
  subfolders: [],
  currentSubfolder: null,
  hasMore: false,
  // 풀스크린
  currentPhotoIdx: 0,
  // 게스트
  guestId: "", guestName: null,
  // 소셜
  reactions: {}, comments: {},
  socialFeedLoaded: false,
  // UI
  view: "loading",  // loading | cover | grid | fullscreen | comments
  uiVisible: true,
  selectMode: false,
  selected: new Set(),
  scrollDirection: "idle",
  commentSheetOpen: false,
  commentSheetPhotoId: null,
};

const _listeners = new Set();

function _notify(keys) {
  for (const fn of _listeners) {
    try { fn(keys, _state); } catch (e) { console.error("[state] listener error", e); }
  }
}

export const stateStore = {
  get(key) { return key ? _state[key] : _state; },
  getAll() { return { ..._state }; },

  set(patch) {
    const keys = Object.keys(patch);
    Object.assign(_state, patch);
    _notify(keys);
  },

  subscribe(fn) {
    _listeners.add(fn);
    return () => _listeners.delete(fn);
  },

  // 환경 감지 (1회)
  detectEnv() {
    const ua = navigator.userAgent;
    const env = {
      isKakaoWebview: /KakaoTalk/i.test(ua),
      isiOS: /iPad|iPhone|iPod/.test(ua),
      hasTouch: 'ontouchstart' in window,
      isMobile: window.matchMedia('(max-width: 768px)').matches,
      isTablet: window.matchMedia('(min-width: 769px) and (max-width: 1024px)').matches,
      isPC: window.matchMedia('(min-width: 1025px)').matches,
      isMini: window.matchMedia('(max-width: 380px)').matches,
      screenWidth: window.innerWidth,
    };
    _state.env = env;
    return env;
  },
};
