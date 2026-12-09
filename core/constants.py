"""全局常量（扩展名集合、版本号、默认编码参数、超时）"""

from . import platform_compat as pc

VIDEO_EXTS = {'.mp4', '.avi', '.mkv', '.mov', '.wmv', '.flv', '.webm', '.m4v', '.ts', '.m2ts'}
IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp', '.tiff', '.tif', '.ico', '.raw', '.cr2', '.nef'}
AUDIO_EXTS = {'.mp3', '.wav', '.aac', '.flac', '.ogg', '.m4a', '.wma'}
ALL_MEDIA_EXTS = VIDEO_EXTS | IMAGE_EXTS | AUDIO_EXTS
APP_VERSION = "5.6.7"
APP_AUTHOR = "遇缘"
APP_REPO_OWNER = "Yuyuano"
APP_REPO_NAME = "MediaConverter"
APP_REPO_URL = f"https://github.com/{APP_REPO_OWNER}/{APP_REPO_NAME}"
APP_RELEASES_URL = f"{APP_REPO_URL}/releases"
APP_LICENSE = "GPLv3"

DEFAULT_CRF = 23
DEFAULT_AUDIO_BITRATE = '192k'
DEFAULT_IMAGE_QUALITY = 85
MAX_HISTORY_RECORDS = 20
# ffprobe 探测超时：Windows 进程启动快，30s 足够；macOS（Gatekeeper 首次校验）、
# Linux（网络盘 / AppImage 解包）冷启动更慢，给 60s
FFMPEG_SUBPROCESS_TIMEOUT = 30 if pc.IS_WINDOWS else 60
