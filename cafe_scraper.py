import os
import re
import json
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from collections import Counter
from playwright.sync_api import sync_playwright
from supabase import create_client, Client

# ================= [사용자 설정 영역] =================
CAFE_ID = "11262350"
CAFE_API_ORIGIN = "https://cafe.naver.com/ca-fe"
CAFE_BOARD_URL = f"https://cafe.naver.com/f-e/cafes/{CAFE_ID}/menus/0?viewType=L&pageSize=50"
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://kfmqoicilcunpahxgyek.supabase.co")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImtmbXFvaWNpbGN1bnBhaHhneWVrIiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTU2ODY0NDcsImV4cCI6MjExMTI2MjQ0N30.s-amBbpBGMSVTMtaiQGVVwVBd8oxXGPGLfLgKwGFhB8")
AUTH_FILE = "naver_auth.json"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TELEGRAM_ALERT_SCORE = 7
# ======================================================

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
status_table_available = True

def send_telegram_raw(text: str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    api_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = json.dumps({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }).encode("utf-8")

    try:
        req = urllib.request.Request(api_url, data=payload, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5)
    except Exception as e:
        print(f"   [텔레그램 발송 실패] {e}")

def send_telegram_alert(title: str, author: str, score: int, summary: str, url: str):
    lines = [
        f"🔥 <b>[디메 맞춤 추천 · {score}점]</b>",
        f"<b>{title}</b>",
        f"👤 {author}"
    ]
    if summary:
        lines.append(f"💡 {summary}")
    lines.append(url)
    send_telegram_raw("\n".join(lines))
    print(f"   [텔레그램 알림 발송] ({score}점) {title}")

def notify_session_expired():
    """세션 만료 시 1회만 텔레그램 경고 발송 (매 실행마다 중복 도배 방지)"""
    already_notified = False
    try:
        st = supabase.table("scraper_status").select("step_message").eq("id", 1).single().execute()
        if st.data and "세션 만료" in (st.data.get("step_message") or ""):
            already_notified = True
    except Exception:
        pass

    if not already_notified:
        msg = (
            "⚠️ <b>[디메 피드 경고] 네이버 로그인 세션 만료</b>\n"
            "쿠키가 만료되어 새 글을 수집하지 못하고 있습니다.\n"
            "PC에서 <code>save_login.py</code> 실행 후 GitHub Secret(<code>NAVER_AUTH_JSON</code>)을 갱신해 주세요."
        )
        send_telegram_raw(msg)
        print("   [텔레그램 경고 발송] 네이버 로그인 세션 만료 알림 전송 완료")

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

def extract_keywords(title, content, author="", member_key="", top_n=8):
    combined = f"{title} {title} {content[:1000]}"
    raw_words = re.findall(r"[가-힣a-zA-Z0-9]{2,}", combined.lower())
    cleaned = []
    for w in raw_words:
        cw = clean_token(w)
        if len(cw) >= 2 and cw not in STOPWORDS and not cw.isdigit():
            cleaned.append(cw)
    top_words = [word for word, _ in Counter(cleaned).most_common(top_n)]
    tags = []
    if member_key:
        tags.append(f"키:{member_key}")
    if author and author != "익명":
        tags.append(f"작성자:{author}")
    return tags + top_words

def make_smart_summary(title: str, full_text: str) -> str:
    """URL·자음남발·단답형 잡음을 제거하고 핵심 정보가 담긴 문장을 선별"""
    if not full_text:
        return ""

    no_url = re.sub(r"https?://\S+|www\.\S+", " ", full_text)
    no_jamo = re.sub(r"[ㅋㅎㅠㅜㅡ]{2,}", " ", no_url)
    clean = re.sub(r"\s+", " ", no_jamo).strip()

    if not clean or clean == title.strip() or len(clean) < 8:
        return ""

    raw_lines = [l.strip() for l in no_jamo.splitlines() if len(l.strip()) >= 8]
    candidates = []
    for line in raw_lines:
        parts = [s.strip() for s in re.split(r"(?<=[.?!다요죠])\s+", line) if len(s.strip()) >= 8]
        candidates.extend(parts if parts else [line])

    if not candidates:
        return clean[:120] + ("..." if len(clean) > 120 else "")

    title_words = set(re.findall(r"[가-힣a-zA-Z0-9]{2,}", title.lower()))
    best_sent = ""
    best_score = -999

    noise_phrases = ("안녕하세요", "반갑습니다", "질문드립니다", "여쭤봅니다", "사진첨부", "이미지", "첨부파일")

    for idx, sent in enumerate(candidates[:10]):
        if any(np in sent for np in noise_phrases) and len(sent) < 20:
            continue
        meaningful_chars = re.findall(r"[가-힣a-zA-Z0-9]", sent)
        if len(meaningful_chars) < 6:
            continue

        words = set(re.findall(r"[가-힣a-zA-Z0-9]{2,}", sent.lower()))
        novel_words = words - title_words

        has_number = 3 if re.search(r"\d+", sent) else 0
        has_info_cue = 2 if re.search(r"(\?|원|만원|퍼|%|사이즈|추천|후기|비교|할인|재고|링크)", sent) else 0
        pos_bonus = 2 if idx < 3 else 0
        score = len(novel_words) + has_number + has_info_cue + pos_bonus

        if score > best_score:
            best_score = score
            best_sent = sent

    if not best_sent:
        best_sent = clean

    if len(best_sent) > 130:
        best_sent = best_sent[:130] + "..."
    return best_sent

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

def penalize_deleted_author(author, member_key=""):
    if member_key:
        kw = f"키:{member_key}"
    elif author and author != "익명":
        kw = f"작성자:{author}"
    else:
        return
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

def fetch_board_list_via_api(page):
    """게시판 목록 API 조회 (양쪽 JSON 구조 지원 및 빈 응답 시 폴백 유도)"""
    list_api_url = (
        f"https://apis.naver.com/cafe-web/cafe2/ArticleListV2dot1.json"
        f"?search.clubid={CAFE_ID}&search.queryType=lastArticle&search.menuid=0"
        f"&search.page=1&search.perPage=50&ad=false"
    )
    res = page.evaluate("""async (url) => {
        try {
            const r = await fetch(url, {
                credentials: 'include',
                headers: {
                    'Accept': 'application/json, text/plain, */*',
                    'X-Cafe-Product': 'pc'
                }
            });
            return { status: r.status, text: await r.text() };
        } catch (e) {
            return { status: 0, text: String(e) };
        }
    }""", list_api_url)

    status = res.get("status", 0)
    raw = res.get("text", "")
    if status != 200 or not raw:
        print(f"   [목록 API 응답 오류] status={status}")
        return None

    try:
        data = json.loads(raw)
        msg = data.get("message", {})
        if str(msg.get("status")) != "200":
            err_code = str(msg.get("error", {}).get("code", ""))
            print(f"   [목록 API 메시지 오류] code={err_code}, body={raw[:150]}")
            if err_code in ("001", "004", "401", "403") or "로그인" in raw:
                return "SESSION_EXPIRED"
            return None

        article_list = msg.get("result", {}).get("articleList", [])
        parsed = []
        for raw_item in article_list:
            if isinstance(raw_item, dict) and "item" in raw_item:
                if raw_item.get("type") not in (None, "ARTICLE"):
                    continue
                item = raw_item["item"]
            else:
                item = raw_item

            if not isinstance(item, dict):
                continue
            if item.get("notice") or item.get("headName") in ("공지", "필독"):
                continue

            aid = str(item.get("articleId") or "").strip()
            title = re.sub(r"\s+", " ", (item.get("subject") or "")).strip()
            if not aid or len(title) < 2:
                continue
            if any(nk in title for nk in NOTICE_KEYWORDS):
                continue

            author = (item.get("writerNickname") or "익명").strip()
            member_key = (item.get("writerMemberKey") or item.get("writerId") or "").strip()
            comment_cnt = int(item.get("commentCount") or 0)
            view_cnt = int(item.get("readCount") or 0)

            parsed.append({
                "article_id": aid,
                "title": title,
                "author": author,
                "member_key": member_key,
                "comment_cnt": comment_cnt,
                "view_cnt": view_cnt
            })

        if not parsed:
            print(f"   [목록 API 파싱 0건] 원본 샘플: {raw[:200]}")
            return None
        return parsed
    except Exception as e:
        print(f"   [목록 API 예외] {e}")
        return None

def parse_article_json(raw: str, status: int):
    """단일 게시글 JSON 응답에서 본문·작성자·memberKey·주요 댓글(작성자/베스트) 추출"""
    if status == 404 or "삭제되었거나" in raw or "존재하지 않는" in raw:
        return {"deleted": True, "content": "", "comments_text": "", "author": "", "member_key": ""}
    if status != 200 or not raw:
        return None

    try:
        data = json.loads(raw)
        result = data.get("result", {})
        article = result.get("article", {})
        writer = article.get("writer", {})
        nick = (writer.get("nick") or "").strip()
        member_key = (writer.get("memberKey") or writer.get("id") or "").strip()

        html_content = article.get("contentHtml", "") or ""
        text_content = re.sub(r"<(br|p|div|/p|/div)[^>]*>", "\n", html_content, flags=re.I)
        text_content = re.sub(r"<[^>]+>", " ", text_content)
        text_content = re.sub(r"&nbsp;|&amp;|&lt;|&gt;|&quot;|&#39;", " ", text_content)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text_content.splitlines()]
        clean_full = "\n".join([l for l in lines if l])

        comments_obj = result.get("comments", {})
        comment_items = comments_obj.get("items", []) if isinstance(comments_obj, dict) else []
        scored_comments = []

        for idx, c in enumerate(comment_items):
            if c.get("isDeleted") or c.get("deleted"):
                continue
            c_body = re.sub(r"\s+", " ", (c.get("content") or "")).strip()
            if len(c_body) < 2:
                continue
            c_writer = c.get("writer", {})
            c_nick = (c_writer.get("nick") or "익명").strip()
            c_mkey = (c_writer.get("memberKey") or c_writer.get("id") or "").strip()
            is_author_reply = bool(c.get("isArticleWriter")) or (member_key and c_mkey == member_key) or (nick and c_nick == nick)
            sympathy = int(c.get("sympathyCount") or c.get("likeCount") or 0)

            priority = (100 if is_author_reply else 0) + sympathy
            prefix = "✍️글쓴이" if is_author_reply else (f"👍{sympathy}" if sympathy > 0 else "💬")
            if len(c_body) > 90:
                c_body = c_body[:90] + "..."
            scored_comments.append((priority, -idx, f"• [{prefix}] {c_nick}: {c_body}"))

        scored_comments.sort(reverse=True)
        top_comments = [line for _, _, line in scored_comments[:3]]
        comments_text = "\n".join(top_comments)

        return {
            "deleted": False,
            "content": clean_full,
            "comments_text": comments_text,
            "author": nick,
            "member_key": member_key
        }
    except Exception:
        return None

def fetch_articles_batch_via_api(page, article_ids, batch_size=7):
    """Promise.all을 이용해 게시글 목록을 batch_size개씩 병렬로 초고속 수집"""
    results = {}
    for i in range(0, len(article_ids), batch_size):
        chunk = article_ids[i:i + batch_size]
        urls = [
            f"https://apis.naver.com/cafe-web/cafe-articleapi/v2.1/cafes/{CAFE_ID}/articles/{aid}?useCafeId=true"
            for aid in chunk
        ]
        raw_list = page.evaluate("""async (urlList) => {
            return await Promise.all(urlList.map(async (u) => {
                try {
                    const r = await fetch(u, { credentials: 'include' });
                    return { status: r.status, text: await r.text() };
                } catch (e) {
                    return { status: 0, text: '' };
                }
            }));
        }""", urls)

        for aid, item in zip(chunk, raw_list):
            results[aid] = parse_article_json(item.get("text", ""), item.get("status", 0))
    return results

def run():
    storage = get_storage_state()
    if not storage:
        print(f"[오류] {AUTH_FILE} 또는 NAVER_AUTH_JSON 설정이 없습니다.")
        return

    is_session_expired = False
    update_status("running", "1/4. 기존 글 및 가중치 조회 중...", 25, reset_start=True)
    print("1. Supabase 기존 글 및 가중치 조회 중...")
    res = supabase.table("cafe_posts").select("article_id, title, author, member_key, is_read, bonus_score").order("created_at", desc=True).limit(300).execute()
    seen_map = {row["article_id"]: row for row in res.data}

    w_res = supabase.table("cafe_weights").select("keyword, weight").execute()
    weight_map = {row["keyword"]: row["weight"] for row in (w_res.data or [])}

    try:
        with sync_playwright() as p:
            update_status("running", "2/4. 카페 API 세션 연결 중...", 40)
            print("2. 브라우저 세션 로드 및 게시판 API 직접 호출 중...")
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(storage_state=storage)
            context.route("**/*", block_heavy_resources)
            page = context.new_page()

            page.goto(CAFE_API_ORIGIN, wait_until="commit", timeout=15000)

            board_items = fetch_board_list_via_api(page)

            if board_items == "SESSION_EXPIRED" or "nid.naver.com" in page.url:
                print("[경고] 네이버 로그인 세션 만료! save_login.py로 세션을 갱신해 주세요.")
                is_session_expired = True
                notify_session_expired()
                browser.close()
                return

            # API 호출 실패 또는 0건 반환 시 게시판 페이지 로드 폴백 실행
            if not board_items:
                print("   [알림] 목록 API 폴백 -> 게시판 페이지 로드 진행")
                page.goto(CAFE_BOARD_URL, wait_until="domcontentloaded", timeout=20000)
                if "nid.naver.com" in page.url:
                    is_session_expired = True
                    notify_session_expired()
                    browser.close()
                    return
                target_container = page.frame(name="cafe_main") or page
                try:
                    target_container.wait_for_selector("a[href*='/articles/'], a.article", timeout=6000)
                except Exception:
                    time.sleep(1.0)
                    target_container = page.frame(name="cafe_main") or page

                links = target_container.locator("a[href*='/articles/'], a.article").all()
                board_items = []
                for link in links:
                    href = link.get_attribute("href") or ""
                    m = re.search(r"/articles/(\d+)", href) or re.search(r"articleid=(\d+)", href)
                    if not m:
                        continue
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
                    if len(title) >= 2 and not title.isdigit() and not any(nk in title for nk in NOTICE_KEYWORDS):
                        board_items.append({
                            "article_id": m.group(1),
                            "title": title,
                            "author": author,
                            "member_key": "",
                            "comment_cnt": comment_cnt,
                            "view_cnt": view_cnt
                        })

            targets = []
            hot_refresh_targets = []
            temp_seen = set()
            current_board_ids = set()

            for item in board_items:
                article_id = item["article_id"]
                title = item["title"]
                author = item["author"]
                current_board_ids.add(article_id)

                if article_id in temp_seen:
                    continue
                temp_seen.add(article_id)

                bonus_score = calc_hot_bonus(item["comment_cnt"], item["view_cnt"])

                if article_id not in seen_map:
                    clean_url = f"https://cafe.naver.com/f-e/cafes/{CAFE_ID}/articles/{article_id}"
                    targets.append((article_id, title, author, item["member_key"], bonus_score, clean_url))
                else:
                    old_bonus = seen_map[article_id].get("bonus_score") or 0
                    if bonus_score > old_bonus:
                        hot_refresh_targets.append((article_id, title, author, bonus_score))
                    elif bonus_score > 0 and bonus_score != old_bonus:
                        supabase.table("cafe_posts").update({"bonus_score": bonus_score}).eq("article_id", article_id).execute()

                if len(targets) >= 35:
                    break

            total_new = len(targets)
            hot_refresh_targets = hot_refresh_targets[:6]
            print(f"3. 수집 대상 새 글: {total_new}개 / 화제성 상승 갱신: {len(hot_refresh_targets)}개")
            update_status("running", f"3/4. 새 글 {total_new}개 및 화제글 병렬 수집 중...", 60)

            ordered_targets = list(reversed(targets))
            all_batch_ids = [t[0] for t in ordered_targets] + [h[0] for h in hot_refresh_targets]
            api_results = fetch_articles_batch_via_api(page, all_batch_ids, batch_size=7) if all_batch_ids else {}

            rows_to_upsert = []

            for idx, (article_id, title, author, list_mkey, bonus_score, full_url) in enumerate(ordered_targets, 1):
                api_res = api_results.get(article_id)
                member_key = list_mkey
                comments_text = ""

                if api_res is not None:
                    if api_res["deleted"]:
                        penalize_deleted_author(author, member_key)
                        continue
                    full_content = api_res["content"]
                    comments_text = api_res["comments_text"]
                    if api_res["member_key"]:
                        member_key = api_res["member_key"]
                    if api_res["author"]:
                        author = api_res["author"]
                else:
                    full_content = ""

                one_line_summary = make_smart_summary(title, full_content)
                keywords = extract_keywords(title, f"{full_content} {comments_text}", author, member_key)

                combined_body = full_content[:1600]
                if comments_text:
                    sep = "\n\n" if combined_body else ""
                    combined_body = f"{combined_body}{sep}[💬 주요 댓글]\n{comments_text}"

                total_score = sum(weight_map.get(k, 0) for k in keywords) + bonus_score
                if total_score >= TELEGRAM_ALERT_SCORE:
                    send_telegram_alert(title, author, total_score, one_line_summary, full_url)

                rows_to_upsert.append({
                    "article_id": article_id,
                    "title": title,
                    "author": author,
                    "member_key": member_key,
                    "preview": one_line_summary,
                    "full_content": combined_body[:2000],
                    "url": full_url,
                    "keywords": keywords,
                    "bonus_score": bonus_score
                })
                print(f"   [수집 완료 {idx}/{total_new}] [{author}] (총점:{total_score}) {title}")

            if rows_to_upsert:
                supabase.table("cafe_posts").upsert(rows_to_upsert).execute()
                print(f"   -> 신규 {len(rows_to_upsert)}개 DB 일괄 저장 완료!")

            for aid, h_title, h_author, new_bonus in hot_refresh_targets:
                api_res = api_results.get(aid)
                if not api_res or api_res.get("deleted"):
                    continue
                full_content = api_res["content"]
                comments_text = api_res["comments_text"]
                m_key = api_res["member_key"] or seen_map[aid].get("member_key", "")
                real_author = api_res["author"] or h_author

                combined_body = full_content[:1600]
                if comments_text:
                    sep = "\n\n" if combined_body else ""
                    combined_body = f"{combined_body}{sep}[💬 주요 댓글]\n{comments_text}"

                update_payload = {
                    "bonus_score": new_bonus,
                    "full_content": combined_body[:2000],
                    "keywords": extract_keywords(h_title, f"{full_content} {comments_text}", real_author, m_key)
                }
                supabase.table("cafe_posts").update(update_payload).eq("article_id", aid).execute()
                print(f"   [화제성 상승 갱신] (🔥+{new_bonus}) {h_title}")

            update_status("running", "4/4. 기존 글 및 오래된 데이터 정리 중...", 92)
            recent_unread = [
                (aid, info["author"], info.get("member_key", "")) for aid, info in list(seen_map.items())[:10]
                if not info.get("is_read") and aid not in current_board_ids and info.get("author") != "익명"
            ]
            if recent_unread:
                chk_ids = [item[0] for item in recent_unread[:3]]
                chk_map = fetch_articles_batch_via_api(page, chk_ids, batch_size=3)
                for aid, old_author, old_mkey in recent_unread[:3]:
                    chk = chk_map.get(aid)
                    if chk and chk["deleted"]:
                        penalize_deleted_author(old_author, old_mkey)
                        supabase.table("cafe_posts").update({"is_read": True}).eq("article_id", aid).execute()

            cutoff_read = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
            supabase.table("cafe_posts").update({"is_read": True}).lt("created_at", cutoff_read).eq("is_read", False).execute()

            supabase.rpc("cleanup_old_cafe_posts").execute()

            browser.close()
        print("4. 모든 작업 종료!")
    finally:
        if is_session_expired:
            update_status("idle", "⚠️ 네이버 로그인 세션 만료", 100)
        else:
            update_status("idle", "수집 완료", 100)

if __name__ == "__main__":
    run()
