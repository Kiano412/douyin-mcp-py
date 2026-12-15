"""URLs and page selectors for Douyin web surfaces.

WARNING: Douyin changes its web UI frequently. Every selector here is a
best-effort guess based on the public page structure and WILL break.
Tools degrade gracefully (returning screenshots / raw text) when a
selector stops matching, so failures are diagnosable.
"""

CREATOR_HOME = "https://creator.douyin.com/"
CREATOR_UPLOAD = "https://creator.douyin.com/creator-micro/content/upload"
WEB_HOME = "https://www.douyin.com/"
WEB_SEARCH = "https://www.douyin.com/search/{keyword}?type=video"

SURFACES = {"creator": CREATOR_HOME, "web": WEB_HOME}

# Heuristics for "are we logged in": presence of a login prompt means no;
# presence of an avatar / account menu means yes.
LOGIN_PROMPT_TEXTS = ["扫码登录", "登录后", "手机号登录", "验证码登录"]
LOGGED_IN_SELECTORS = [
    "img[class*='avatar']",
    "[class*='user-info']",
    "[data-e2e='user-avatar']",
]
NICKNAME_SELECTORS = [
    "[class*='nickname']",
    "[class*='user-name']",
    "[data-e2e='user-name']",
]

# QR code element candidates on login pages.
QRCODE_SELECTORS = [
    "img[src*='qrcode']",
    "img[alt*='二维码']",
    "canvas[class*='qrcode']",
    "[class*='qrcode'] img",
    "[class*='qr-code'] img",
]

# Search result cards (web surface).
SEARCH_CARD_SELECTORS = [
    "[data-e2e='search-card-item']",
    "li[class*='search-result']",
    "div[class*='video-card']",
]

# Creator-center upload page.
UPLOAD_INPUT_SELECTOR = "input[type='file']"
TITLE_INPUT_SELECTORS = [
    "input[placeholder*='标题']",
    "div[contenteditable='true']",
    "textarea[placeholder*='标题']",
]
DESC_INPUT_SELECTORS = [
    "div[contenteditable='true'][class*='editor']",
    "textarea[placeholder*='简介']",
    "div[contenteditable='true']",
]
PUBLISH_BUTTON_TEXTS = ["发布", "立即发布"]
