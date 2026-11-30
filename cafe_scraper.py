import os
import re
import json
import time
from datetime import datetime, timezone, timedelta
from collections import Counter
from playwright.sync_api import sync_playwright
from supabase import create_client, Client

# ================= [사용자 설정 영역] =================
CAFE_ID = "11262350"
CAFE_BOARD_URL = f"https://cafe.naver.com/f-e/cafes/{CAFE_ID}/menus/0?viewType=L&pageSize=50"
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://kfmqoicilcunpahxgyek.supabase.co")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImtmbXFvaWNpbGN1bnBhaHhneWVrIiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTU2ODY0NDcsImV4cCI6MjExMTI2MjQ0N30.s-amBbpBGMSVTMtaiQGVVwVBd8oxXGPGLfLgKwGFhB8")
AUTH_FILE = "naver_auth.json"
# ======================================================

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
status_table_available = True

def update_status(status: str, message: str, progress: int, reset_start: bool = False):
    global status_table_available
    if not status_table_available:
        return
    payload = {
        "status": status,
        "step_message": message,
        "progress": progress,
        "updated_at": datetime.now(timezone.utc).isoformat()
    }
    if reset_start:
        payload["started_at"] = datetime.now(timezone.utc).isoformat()
    try:
        supabase.table("scraper_status").update(payload).eq("id", 1).execute()
    except Exception as e:
        if "PGRST205" in str(e) or "scraper_status" in str(e):
            status_table_available = False
            print("[안내] scraper_status 테이블이 없어 상태 업데이트를 생략합니다.")
        else:
            print(f"[상태 업데이트 실패] {e}")

STOPWORDS = {
    "오늘", "내일", "어제", "지금", "방금", "진짜", "정말", "너무", "그냥", "혹시", "질문", "문의",
    "입니다", "있습니다", "합니다", "하는", "있는", "없는", "같아요", "감사합니다", "고맙습니다",
    "안녕하세요", "반갑습니다", "등업", "출석", "체크", "가입", "인사", "이거", "저거", "그거",
    "어떻게", "왜이렇게", "요즘", "다들", "분들", "사람", "생각", "정도", "하나", "관련", "추천"
}

JOSA_PATTERN = re.compile(r"(은|는|이|가|을|를|의|에|에서|에게|께|한테|으로|로|와|과|랑|이랑|도|만|까지|부터|마저|조차|이나|나|좀|요)$")
NOTICE_KEYWORDS = ("[공지]", "[필독공지]", "[필독]", "[진행중]", "[안내]", "바로가기' 추가 방법", "게시판' 생성 공지")

def clean_token(word):
    if len(word) >= 3:
        word = JOSA_PATTERN.sub("", word)
    return word

def extract_keywords(title, content, author="", top_n=8):
    combined = f"{title} {title} {content[:1000]}"
    raw_words = re.findall(r"[가-힣a-zA-Z0-9]{2,}", combined.lower())
    cleaned = []
    for w in raw_words:
        cw = clean_token(w)
        if len(cw) >= 2 and cw not in STOPWORDS and not cw.isdigit():
            cleaned.append(cw)
    top_words = [word for word, _ in Counter(cleaned).most_common(top_n)]
    if author and author != "익명":
        return [f"작성자:{author}"] + top_words
    return top_words

def calc_hot_bonus(comment_cnt, view_cnt):
    bonus = 0
    if comment_cnt >= 10:
        bonus += 3
    elif comment_cnt >= 5:
        bonus += 1
    if view_cnt >= 300:
        bonus += 2
    elif view_cnt >= 150:
        bonus += 1
    return bonus

def penalize_deleted_author(author):
    if not author or author == "익명":
        return
    kw = f"작성자:{author}"
    res = supabase.table("cafe_weights").select("weight").eq("keyword", kw).execute()
    curr_w = res.data[0]["weight"] if res.data else 0
    new_w = curr_w - 5
    supabase.table("cafe_weights").upsert({"keyword": kw, "weight": new_w}).execute()
    print(f"   [글삭튀 감점] {author} ({curr_w} -> {new_w})")

def get_storage_state():
    env_auth = os.environ.get("NAVER_AUTH_JSON")
    if env_auth:
        return json.loads(env_auth)
    if os.path.exists(AUTH_FILE):
        return AUTH_FILE
    return None

def block_heavy_resources(route):
    if route.request.resource_type in ["image", "media", "font", "stylesheet"]:
        route.abort()
    else:
        route.continue_()

def fetch_article_via_api(page, article_id):
    """브라우저 쿠키를 사용해 네이버 카페 API로 본문·작성자를 0.2초 만에 직접 조회"""
    api_url = f"https://apis.naver.com/cafe-web/cafe-articleapi/v2.1/cafes/{CAFE_ID}/articles/{article_id}?useCafeId=true"
    try:
        res = page.evaluate("""async (url) => {
            try {
                const r = await fetch(url, { credentials: 'include' });
                return { status: r.status, text: await r.text() };
            } catch (e) {
                return { status: 0, text: '' };
            }
        }""", api_url)

        status = res.get("status", 0)
        raw = res.get("text", "")
        if status == 404 or "삭제되었거나" in raw or "존재하지 않는" in raw:
            return {"deleted": True, "content": "", "author": ""}
        if status != 200 or not raw:
            return None

        data = json.loads(raw)
        result = data.get("result", {})
        article = result.get("article", {})
        writer = article.get("writer", {})
        nick = writer.get("nick", "").strip()
        html_content = article.get("contentHtml", "") or ""
        text_content = re.sub(r"<[^>]+>", " ", html_content)
        text_content = re.sub(r"&nbsp;|&amp;|&lt;|&gt;|&quot;|&#39;", " ", text_content)
        return {"deleted": False, "content": text_content, "author": nick}
    except Exception:
        return None

def run():
    storage = get_storage_state()
    if not storage:
        print(f"[오류] {AUTH_FILE} 또는 NAVER_AUTH_JSON 설정이 없습니다.")
        return

    update_status("running", "1/4. 기존 글 목록 조회 중...", 25, reset_start=True)
    print("1. Supabase 기존 글 목록 조회 중...")
    res = supabase.table("cafe_posts").select("article_id, author, is_read").order("created_at", desc=True).limit(300).execute()
    seen_map = {row["article_id"]: row for row in res.data}

    try:
        with sync_playwright() as p:
            update_status("running", "2/4. 카페 게시판 접속 중...", 40)
            print("2. 브라우저 실행 및 카페 접속 중...")
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(storage_state=storage)
            context.route("**/*", block_heavy_resources)
            page = context.new_page()

            page.goto(CAFE_BOARD_URL, wait_until="domcontentloaded", timeout=20000)

            if "nid.naver.com" in page.url:
                print("[경고] 네이버 로그인 세션 만료! save_login.py로 세션을 갱신해 주세요.")
                browser.close()
                update_status("idle", "로그인 세션 만료", 100)
                return

            target_container = page.frame(name="cafe_main") or page
            try:
                target_container.wait_for_selector("a[href*='/articles/'], a.article", timeout=6000)
            except Exception:
                time.sleep(1.0)
                target_container = page.frame(name="cafe_main") or page

            links = target_container.locator("a[href*='/articles/'], a.article").all()

            targets = []
            temp_seen = set()
            current_board_ids = set()

            for link in links:
                href = link.get_attribute("href")
                if not href:
                    continue

                m = re.search(r"/articles/(\d+)", href) or re.search(r"articleid=(\d+)", href)
                if not m:
                    continue
                article_id = m.group(1)
                current_board_ids.add(article_id)

                parent_tr = link.locator("xpath=ancestor::tr[1]")
                author = "익명"
                comment_cnt = 0
                view_cnt = 0

                if parent_tr.count() > 0:
                    tr_class = parent_tr.get_attribute("class") or ""
                    if "notice" in tr_class.lower():
                        continue
                    first_td = parent_tr.locator("td").first
                    if first_td.count() > 0 and any(k in first_td.inner_text() for k in ("공지", "필독")):
                        continue

                    author_loc = parent_tr.locator(".td_name a, [class*='nickname'], [class*='writer'], td:nth-child(3)")
                    if author_loc.count() > 0:
                        raw_author = re.sub(r"\s+", " ", author_loc.first.inner_text()).strip()
                        if raw_author and not raw_author.isdigit():
                            author = raw_author

                    cmt_loc = parent_tr.locator("a.cmt, [class*='comment'], [class*='cmt']")
                    if cmt_loc.count() > 0:
                        cmt_match = re.search(r"\d+", cmt_loc.first.inner_text())
                        if cmt_match:
                            comment_cnt = int(cmt_match.group())

                    view_loc = parent_tr.locator(".td_view, [class*='view'], td:nth-child(5)")
                    if view_loc.count() > 0:
                        view_txt = view_loc.first.inner_text().replace(",", "").strip()
                        if view_txt.isdigit():
                            view_cnt = int(view_txt)

                title = re.sub(r"\s+", " ", link.inner_text()).strip()
                if len(title) < 2 or title.isdigit() or article_id in temp_seen:
                    continue
                if any(nk in title for nk in NOTICE_KEYWORDS):
                    continue

                temp_seen.add(article_id)
                bonus_score = calc_hot_bonus(comment_cnt, view_cnt)

                if article_id not in seen_map:
                    clean_url = f"https://cafe.naver.com/f-e/cafes/{CAFE_ID}/articles/{article_id}"
                    targets.append((article_id, title, author, bonus_score, clean_url))
                elif bonus_score > 0:
                    supabase.table("cafe_posts").update({"bonus_score": bonus_score}).eq("article_id", article_id).execute()

                if len(targets) >= 35:
                    break

            total_new = len(targets)
            print(f"3. 수집 대상 새 글: {total_new}개")
            update_status("running", f"3/4. 새 글 {total_new}개 고속 수집 중...", 55)

            rows_to_upsert = []

            for idx, (article_id, title, author, bonus_score, full_url) in enumerate(reversed(targets), 1):
                api_res = fetch_article_via_api(page, article_id)

                if api_res is not None:
                    if api_res["deleted"]:
                        penalize_deleted_author(author)
                        continue
                    content = api_res["content"]
                    if author == "익명" and api_res["author"]:
                        author = api_res["author"]
                else:
                    # API 차단/실패 시에만 짧은 타임아웃(5초)으로 페이지 직접 이동
                    is_deleted = False
                    def handle_dialog(dialog):
                        nonlocal is_deleted
                        if "삭제" in dialog.message or "존재하지" in dialog.message:
                            is_deleted = True
                        dialog.dismiss()

                    page.on("dialog", handle_dialog)
                    try:
                        page.goto(full_url, wait_until="domcontentloaded", timeout=5000)
                    except Exception:
                        page.remove_listener("dialog", handle_dialog)
                        # 본문 파싱에 실패해도 제목·작성자 기반으로 누락 없이 저장
                        content = ""
                    else:
                        if is_deleted:
                            page.remove_listener("dialog", handle_dialog)
                            penalize_deleted_author(author)
                            continue
                        post_container = page.frame(name="cafe_main") or page
                        content = ""
                        for sel in [".se-main-container", ".se-component-content", ".ContentRenderer", ".article_viewer", "[class*='ArticleViewer']"]:
                            loc = post_container.locator(sel)
                            if loc.count() > 0:
                                joined = " ".join(t.strip() for t in loc.all_inner_texts() if t.strip())
                                if len(joined) > 2:
                                    content = joined
                                    break
                        page.remove_listener("dialog", handle_dialog)

                clean_preview = re.sub(r"\s+", " ", content).strip()
                if clean_preview == title.strip():
                    clean_preview = ""
                elif len(clean_preview) > 180:
                    clean_preview = clean_preview[:180] + "..."

                keywords = extract_keywords(title, clean_preview, author)

                rows_to_upsert.append({
                    "article_id": article_id,
                    "title": title,
                    "author": author,
                    "preview": clean_preview,
                    "url": full_url,
                    "keywords": keywords,
                    "bonus_score": bonus_score
                })
                print(f"   [수집 완료 {idx}/{total_new}] [{author}] (화제+{bonus_score}) {title}")

            # DB에 한 번에 일괄 저장 (네트워크 왕복 35회 -> 1회로 단축)
            if rows_to_upsert:
                supabase.table("cafe_posts").upsert(rows_to_upsert).execute()
                print(f"   -> 총 {len(rows_to_upsert)}개 DB 일괄 저장 완료!")

            # 글삭튀 샘플 감시도 API로 0.2초 만에 처리
            update_status("running", "4/4. 기존 글 상태 정리 중...", 92)
            recent_unread = [
                (aid, info["author"]) for aid, info in list(seen_map.items())[:10]
                if not info.get("is_read") and aid not in current_board_ids and info.get("author") != "익명"
            ]
            for aid, old_author in recent_unread[:2]:
                chk = fetch_article_via_api(page, aid)
                if chk and chk["deleted"]:
                    penalize_deleted_author(old_author)
                    supabase.table("cafe_posts").update({"is_read": True}).eq("article_id", aid).execute()

            cutoff = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
            supabase.table("cafe_posts").update({"is_read": True}).lt("created_at", cutoff).eq("is_read", False).execute()

            browser.close()
        print("4. 모든 작업 종료!")
    finally:
        update_status("idle", "수집 완료", 100)

if __name__ == "__main__":
    run()
