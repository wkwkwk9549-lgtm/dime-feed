import os
import re
import time
from collections import Counter
from playwright.sync_api import sync_playwright
from supabase import create_client, Client

# ================= [사용자 설정 영역] =================
CAFE_BOARD_URL = "https://cafe.naver.com/f-e/cafes/11262350/menus/0?viewType=L"
SUPABASE_URL = "여기에_SUPABASE_URL_입력"
SUPABASE_KEY = "여기에_SUPABASE_ANON_KEY_입력"
AUTH_FILE = "naver_auth.json"
# ======================================================

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

STOPWORDS = {
    "오늘", "내일", "지금", "진짜", "정말", "너무", "그냥", "혹시", "질문", "문의",
    "입니다", "있습니다", "합니다", "하는", "있는", "없는", "같아요", "감사합니다",
    "안녕하세요", "반갑습니다", "등업", "출석", "체크", "가입", "인사"
}
NOTICE_KEYWORDS = ("[공지]", "[필독공지]", "[필독]", "[진행중]", "[안내]", "바로가기' 추가 방법", "게시판' 생성 공지")

def extract_keywords(title, content, top_n=8):
    combined = f"{title} {title} {content[:1000]}"
    words = re.findall(r"[가-힣a-zA-Z0-9]{2,}", combined.lower())
    filtered = [w for w in words if w not in STOPWORDS and not w.isdigit()]
    return [word for word, _ in Counter(filtered).most_common(top_n)]

def run():
    # 이미 DB에 저장된 최신 글 ID 목록 조회
    res = supabase.table("cafe_posts").select("article_id").order("created_at", desc=True).limit(500).execute()
    seen_set = {row["article_id"] for row in res.data}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(storage_state=AUTH_FILE)
        page = context.new_page()
        
        page.goto(CAFE_BOARD_URL, wait_until="networkidle")
        time.sleep(2)
        
        target_container = page.frame(name="cafe_main") or page
        links = target_container.locator("tr:not([class*='notice']) a[href*='/articles/'], a.article").all()
        
        targets = []
        temp_seen = set()
        
        for link in links:
            href = link.get_attribute("href")
            if not href:
                continue
            
            parent_tr = link.locator("xpath=ancestor::tr[1]")
            if parent_tr.count() > 0:
                tr_class = parent_tr.get_attribute("class") or ""
                if "notice" in tr_class.lower():
                    continue
                first_td = parent_tr.locator("td").first
                if first_td.count() > 0 and any(k in first_td.inner_text() for k in ("공지", "필독")):
                    continue

            m = re.search(r"/articles/(\d+)", href) or re.search(r"articleid=(\d+)", href)
            if not m:
                continue
                
            article_id = m.group(1)
            title = re.sub(r"\s+", " ", link.inner_text()).strip()
            
            if len(title) < 2 or title.isdigit() or article_id in temp_seen:
                continue
            if any(nk in title for nk in NOTICE_KEYWORDS):
                continue
            
            temp_seen.add(article_id)
            if article_id not in seen_set:
                clean_url = f"https://cafe.naver.com/f-e/cafes/11262350/articles/{article_id}"
                targets.append((article_id, title, clean_url))
            
            if len(targets) >= 20:
                break

        for article_id, title, full_url in reversed(targets):
            page.goto(full_url, wait_until="networkidle")
            time.sleep(2)
            
            post_container = page.frame(name="cafe_main") or page
            content = ""
            for sel in [".se-main-container", ".ContentRenderer", ".article_viewer", "[class*='ArticleViewer']"]:
                loc = post_container.locator(sel)
                if loc.count() > 0 and len(loc.first.inner_text().strip()) > 5:
                    content = loc.first.inner_text().strip()
                    break
            
            if not content:
                continue

            keywords = extract_keywords(title, content)
            clean_preview = re.sub(r"\s+", " ", content)[:180] + "..."
            
            supabase.table("cafe_posts").upsert({
                "article_id": article_id,
                "title": title,
                "preview": clean_preview,
                "url": full_url,
                "keywords": keywords
            }).execute()
            print(f"[DB 저장 완료] {title}")

        browser.close()

if __name__ == "__main__":
    run()
