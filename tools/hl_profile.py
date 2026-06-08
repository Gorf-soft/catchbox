"""하이라이트 설계용 메타데이터 프로파일러 — 읽기 전용. catchbox.db 0 변경."""
import sqlite3, time, math
from collections import Counter, defaultdict
from datetime import datetime

con = sqlite3.connect("file:data/catchbox.db?mode=ro", uri=True)
con.row_factory = sqlite3.Row
c = con.cursor()

def q(sql, params=()):
    return c.execute(sql, params).fetchall()

NOW = time.time()
print("="*70)
# 0) 출처(폴더) 분포
print("[0] 출처(sources) — source_id → path")
for r in q("SELECT id,path,label FROM sources ORDER BY id"):
    n = q("SELECT COUNT(*) n FROM items WHERE source_id=? AND is_hidden=0",(r["id"],))[0]["n"]
    print(f"  src{r['id']:>3} n={n:>6}  {r['label']}  | {r['path']}")

total = q("SELECT COUNT(*) n FROM items WHERE is_hidden=0")[0]["n"]
print(f"\n[1] 전체 활성 항목: {total}")

# type 분포
print("\n[2] type 분포")
for r in q("SELECT type,COUNT(*) n FROM items WHERE is_hidden=0 GROUP BY type ORDER BY n DESC"):
    print(f"  {r['type']:>6}: {r['n']:>6} ({100*r['n']/total:.1f}%)")

photos = q("SELECT COUNT(*) n FROM items WHERE is_hidden=0 AND type='photo'")[0]["n"]
videos = q("SELECT COUNT(*) n FROM items WHERE is_hidden=0 AND type='video'")[0]["n"]

def pct(n, d): return f"{100*n/d:.1f}%" if d else "-"

# 메타 보유율
print("\n[3] 메타 보유율 (사진+영상 기준)")
pv = q("SELECT COUNT(*) n FROM items WHERE is_hidden=0 AND type IN('photo','video')")[0]["n"]
for col,label in [("taken_at IS NOT NULL AND taken_at>0","taken_at>0(촬영일 있음)"),
                  ("taken_at=0","taken_at=0(날짜 미상)"),
                  ("taken_at IS NULL","taken_at NULL"),
                  ("gps_lat IS NOT NULL","GPS 있음"),
                  ("place_key IS NOT NULL","place_key 있음"),
                  ("cam_make IS NOT NULL","cam_make 있음"),
                  ("cam_model IS NOT NULL","cam_model 있음"),
                  ("exif_scanned=1","exif_scanned=1(스캔됨)"),
                  ("is_favorite=1","즐겨찾기"),
                  ("width IS NOT NULL AND width>0","해상도 있음")]:
    n = q(f"SELECT COUNT(*) n FROM items WHERE is_hidden=0 AND type IN('photo','video') AND ({col})")[0]["n"]
    print(f"  {label:<24}: {n:>6} / {pv}  ({pct(n,pv)})")

# 출처별 GPS/cam 보유율 (아이폰 vs 갤럭시 차이 가늠)
print("\n[4] 출처별 GPS/cam/촬영일 보유율 (사진+영상)")
for r in q("SELECT id,label FROM sources ORDER BY id"):
    base = q("SELECT COUNT(*) n FROM items WHERE is_hidden=0 AND type IN('photo','video') AND source_id=?",(r["id"],))[0]["n"]
    if base==0: continue
    g = q("SELECT COUNT(*) n FROM items WHERE is_hidden=0 AND type IN('photo','video') AND source_id=? AND gps_lat IS NOT NULL",(r["id"],))[0]["n"]
    cm= q("SELECT COUNT(*) n FROM items WHERE is_hidden=0 AND type IN('photo','video') AND source_id=? AND cam_make IS NOT NULL",(r["id"],))[0]["n"]
    tk= q("SELECT COUNT(*) n FROM items WHERE is_hidden=0 AND type IN('photo','video') AND source_id=? AND taken_at>0",(r["id"],))[0]["n"]
    mk= q("SELECT cam_make,COUNT(*) n FROM items WHERE is_hidden=0 AND source_id=? AND cam_make IS NOT NULL GROUP BY cam_make ORDER BY n DESC LIMIT 3",(r["id"],))
    mks = ", ".join(f"{x['cam_make']}({x['n']})" for x in mk)
    print(f"  src{r['id']} n={base:>6} | GPS {pct(g,base):>6} | cam {pct(cm,base):>6} | 촬영일 {pct(tk,base):>6} | {r['label']}  {mks}")

# 촬영장비 분포
print("\n[5] cam_model 상위")
for r in q("SELECT cam_make,cam_model,COUNT(*) n FROM items WHERE is_hidden=0 AND cam_model IS NOT NULL GROUP BY cam_make,cam_model ORDER BY n DESC LIMIT 12"):
    print(f"  {r['n']:>6}  {r['cam_make']} {r['cam_model']}")

# 연도 분포 (촬영일 기준)
print("\n[6] 촬영연도 분포 (taken_at>0)")
yr = Counter()
for r in q("SELECT taken_at FROM items WHERE is_hidden=0 AND type IN('photo','video') AND taken_at>0"):
    yr[datetime.fromtimestamp(r["taken_at"]).year]+=1
for y in sorted(yr, reverse=True):
    print(f"  {y}: {yr[y]:>6}")

# "몇 년 전 오늘" 후보 — 오늘 월일 ±윈도우, 과거연도 분포
print("\n[7] '몇 년 전 오늘' 후보 — 오늘(6/8) 기준 윈도우별 과거연도 장수")
today = datetime.fromtimestamp(NOW)
def doy(d): return d.timetuple().tm_yday
t_doy = doy(today)
rows = q("SELECT taken_at,type,is_favorite FROM items WHERE is_hidden=0 AND type IN('photo','video') AND taken_at>0")
for win in (0,1,3,7):
    by_year = defaultdict(lambda:[0,0])  # year->[count,videos]
    for r in rows:
        d = datetime.fromtimestamp(r["taken_at"])
        if d.year>=today.year: continue
        dd = abs(doy(d)-t_doy); dd=min(dd,365-dd)
        if dd<=win:
            by_year[d.year][0]+=1
            if r["type"]=="video": by_year[d.year][1]+=1
    yrs = sorted(by_year)
    tot = sum(v[0] for v in by_year.values())
    detail = " ".join(f"{y}:{by_year[y][0]}(v{by_year[y][1]})" for y in yrs)
    print(f"  ±{win}일: 과거 {len(yrs)}개 연도, 총 {tot}장  [{detail}]")

# 하루 촬영 장수 분포 (특별한 날 임계 산정용) — 촬영일 모드
print("\n[8] 하루 촬영 장수 분포 (taken_at>0, 사진+영상)")
day = Counter()
for r in rows:
    d = datetime.fromtimestamp(r["taken_at"])
    day[(d.year,d.month,d.day)]+=1
counts = sorted(day.values())
if counts:
    def pctl(p): return counts[min(len(counts)-1,int(len(counts)*p))]
    med = counts[len(counts)//2]
    mad = sorted(abs(x-med) for x in counts)[len(counts)//2]
    print(f"  촬영한 날 수: {len(counts)}  | 하루 median={med} MAD={mad}")
    print(f"  분포 p50={pctl(.5)} p75={pctl(.75)} p90={pctl(.9)} p95={pctl(.95)} p99={pctl(.99)} max={counts[-1]}")
    big = [d for d,n in day.items() if n>=med*3 and n>=15]
    print(f"  '밀집한 날'(>=median*3 & >=15장): {len(big)}개")

# place_key 분포 (home 추론 가능성)
print("\n[9] place_key 분포 (GPS 있는 항목)")
pk = Counter()
night = Counter()
for r in q("SELECT place_key,taken_at FROM items WHERE is_hidden=0 AND place_key IS NOT NULL AND taken_at>0"):
    pk[r["place_key"]]+=1
    h = datetime.fromtimestamp(r["taken_at"]).hour
    if h>=21 or h<=6: night[r["place_key"]]+=1
print(f"  고유 place_key 수: {len(pk)}  | GPS+촬영일 항목: {sum(pk.values())}")
print("  상위 place_key(전체 / 야간):")
for p,n in pk.most_common(6):
    print(f"    {p:<18} 전체 {n:>5}  야간 {night.get(p,0):>5}")

# 해상도 반복(스크린샷 세션 탐지 근거) — cam_make 없는 것 중
print("\n[10] 반복 해상도 상위 (cam_make 없음 — 스크린샷/저장 추정)")
res = Counter()
for r in q("SELECT width,height FROM items WHERE is_hidden=0 AND type='photo' AND cam_make IS NULL AND gps_lat IS NULL AND width>0"):
    res[(r["width"],r["height"])]+=1
for (w,h),n in res.most_common(10):
    ar = max(w,h)/max(1,min(w,h))
    print(f"    {w}x{h}  n={n:>5}  ar={ar:.2f}")

# 영상 duration 분포
print("\n[11] 영상 duration 분포(초)")
durs = sorted(r["duration"] for r in q("SELECT duration FROM items WHERE is_hidden=0 AND type='video' AND duration>0"))
if durs:
    def dp(p): return durs[min(len(durs)-1,int(len(durs)*p))]
    print(f"  영상(길이 있음): {len(durs)}  p25={dp(.25):.0f} p50={dp(.5):.0f} p75={dp(.75):.0f} p90={dp(.9):.0f} max={durs[-1]:.0f}")
    for lo,hi,lab in [(0,2,"<2s"),(2,5,"2-5s"),(5,90,"5-90s"),(90,180,"90-180s"),(180,600,"3-10m"),(600,1e9,">10m")]:
        n=sum(1 for d in durs if lo<=d<hi)
        print(f"    {lab:<8}: {n}")

# rel(폴더명) 키워드 분포
print("\n[12] rel 경로 키워드 분포 (사진+영상)")
kw = Counter()
for r in q("SELECT rel FROM items WHERE is_hidden=0 AND type IN('photo','video') AND rel IS NOT NULL"):
    s=(r["rel"] or "").lower()
    for k in ["dcim","camera","screenshot","스크린샷","download","kakao","telegram","whatsapp","vid","img","pxl"]:
        if k in s: kw[k]+=1
for k,n in kw.most_common():
    print(f"    {k:<12}: {n}")

con.close()
print("\n"+"="*70+"\n완료 (DB 읽기 전용, 변경 없음)")
