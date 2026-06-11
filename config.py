from gsuid_core.data_store import get_res_path
from gsuid_core.utils.plugins_config.models import GSC, GsStrConfig
from gsuid_core.utils.plugins_config.gs_config import StringConfig

CONFIG_DEFAULT: dict[str, GSC] = {
    "proxy_url": GsStrConfig(
        "七麦接口代理地址",
        "用于访问 api.qimai.cn。留空则直连；仅支持 HTTP/HTTPS 代理，例如 http://127.0.0.1:7890。",
        "",
    ),
    "qimai_cookie": GsStrConfig(
        "七麦登录 Cookie",
        "用于查询七麦较早历史榜单。请填 qimai.cn 登录后的完整 Cookie；留空时只能查询七麦未登录开放的数据范围。",
        "",
    ),
}

CONFIG_PATH = get_res_path("QimaiRank") / "config.json"
qimai_config = StringConfig("QimaiRank", CONFIG_PATH, CONFIG_DEFAULT)


def _config_str(key: str) -> str:
    return str(qimai_config.get_config(key).data or "").strip()


def get_proxy_url() -> str:
    return _config_str("proxy_url")


def get_qimai_cookie() -> str:
    return _config_str("qimai_cookie")
