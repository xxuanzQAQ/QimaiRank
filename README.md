# QimaiRank

QimaiRank 是一个 GsCore 插件，用于查询七麦数据的 iOS App Store 总榜排行。插件默认前缀为 `ls`，支持畅销榜、免费榜、付费榜、关键词搜索、Top N 和多应用对比。

## 安装

1. 将本目录放到 `gsuid_core/plugins/QimaiRank`。
2. 重启 GsCore。
3. 在 WebConsole 的插件配置里按需设置 `proxy_url` 或 `qimai_cookie`。

插件本身只使用 Python 标准库和 GsCore 已提供的渲染能力。若当前环境没有可用的 HTML 渲染后端，图片渲染失败时会自动回退为文本结果。

## 命令

所有命令都需要加前缀 `ls`：

```text
ls畅销榜
ls畅销榜 top50
ls畅销榜 原神
ls免费榜 美国 top20
ls付费榜 日本 2026-06-01
ls畅销榜 对比 原神 鸣潮 崩坏星穹铁道
```

支持的榜单：

- `畅销榜` / `总畅销榜` / `grossing`
- `免费榜` / `总免费榜` / `free`
- `付费榜` / `总付费榜` / `paid`

支持的地区包含中国、美国、英国、日本、韩国、中国香港、中国台湾、中国澳门、加拿大、澳大利亚、新加坡、德国、法国、俄罗斯、印度、泰国、马来西亚、越南、印度尼西亚、菲律宾、巴西、墨西哥、意大利、西班牙、荷兰、土耳其、沙特阿拉伯。

## 配置

配置项在 GsCore 插件配置中维护：

- `proxy_url`：访问 `api.qimai.cn` 使用的 HTTP/HTTPS 代理，留空直连。
- `qimai_cookie`：七麦登录 Cookie。只在查询较早历史榜单受限时需要配置。

## License

GPL-3.0-or-later
