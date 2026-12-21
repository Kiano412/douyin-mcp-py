"""URLs and page selectors for Douyin web surfaces.

WARNING: Douyin changes its web UI frequently. Every selector here is a
best-effort guess based on the public page structure and WILL break.
Tools degrade gracefully (returning screenshots / raw text) when a
selector stops matching, so failures are diagnosable.
"""

CREATOR_HOME = "https://creator.douyin.com/"
CREATOR_UPLOAD = "https://creator.douyin.com/creator-micro/content/upload"
CREATOR_MANAGE = "https://creator.douyin.com/creator-micro/content/manage"
CREATOR_WORK_DETAIL = "https://creator.douyin.com/creator-micro/work-management/work-detail/{work_id}"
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

# Cover-editor dialog (may auto-open after upload, or via 编辑封面 entry).
COVER_DIALOG_SELECTORS = [
    "[class*='cover'] [role='dialog']",
    "[role='dialog'][class*='cover']",
    "div[class*='cover-editor']",
    "div[class*='coverEditor']",
]
COVER_DIALOG_TEXTS = ["编辑封面", "封面编辑", "设置封面", "选择封面"]
COVER_FAILURE_TEXTS = ["封面上传失败", "上传失败，请稍后重试", "封面设置失败"]
COVER_SUCCESS_TEXTS = ["封面上传成功", "上传成功", "封面已更新"]
COVER_OPEN_BUTTON_TEXTS = ["编辑封面", "设置封面", "更换封面", "选择封面"]  # 编辑图片只是栏目标题,点了不开编辑器 (2026-12-17 实测)
COVER_CONFIRM_BUTTON_TEXTS = ["完成", "确定", "确认", "保存"]
COVER_CLOSE_BUTTON_TEXTS = ["取消", "关闭", "跳过", "使用默认封面"]
COVER_RETRY_BUTTON_TEXTS = ["重新上传", "重试", "重新选择"]
# Dialog-scoped only. A generic image file input would also match the
# main image-text upload box and could replace the post's own images
# with the cover file, so it must never be used as a cover fallback.
COVER_FILE_INPUT_SELECTORS = [
    "div[class*='cover-upload'] input[type='file']",
    "[role='dialog'] input[type='file']",
    "[class*='modalOverlay'] input[type='file']",
    "div[class*='cover-editor'] input[type='file']",
    "div[class*='coverEditor'] input[type='file']",
]
