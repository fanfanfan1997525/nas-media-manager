# NAS Media Manager

一款面向 **极空间（ZOS / 极影视）、群晖、飞牛 fnOS、威联通、Unraid** 等家庭 NAS 设计的轻量级 Docker 本地媒体库管理工具。

专注于解决传统重型媒体服务器（如 Jellyfin 在低速机械盘上滚动卡顿、在线插件乱覆写 NFO、整理文件容易破坏 PT/BT 做种、外挂中文字幕难找）等痛点。

---

## 核心特性

1. **原地整理，不移动原视频、零破坏做种**
   - 直接在原视频目录补全兼容 **极影视 / Emby / Jellyfin / Kodi / Infuse / VidHub** 的标准 `<视频名>.nfo` + `movie.nfo`（自带 `<lockdata>true</lockdata>` 防第三方服务误覆写）、自动裁剪竖版封面 `poster.jpg`、高清背景图 `fanart.jpg` 及本地 `.actors/` 头像。
   - 支持智能编号解析（标准 `PREFIX-123`、数字前缀 `300XXXX-123`、零填充编号、父目录兜底、多集分盘 `CD1/CD2/-A/-B` 自动识别）。
2. **自定义元数据源（零内置站点，按需配置）**
   - 本程序不内置任何第三方站点地址或代理节点。
   - 用户可在 Web 界面 **「设置与认证 → 自定义元数据源」** 中自行填写兼容标准 `/{ID}` 详情页与 `/search/{ID}` 检索页结构的站点域名、备用镜像与可选 Cookie，并内置代理支持与一键连通性检测。
3. **多源中文字幕自动检索与精选**
   - 支持 **SubtitleCat、OpenSubtitles API v1、SubHD、Assrt** 多源聚合检索、评分优选与手动挑选中文字幕，也支持网页端直接上传本地 `.srt / .ass / .zip`。
   - 自动解压压缩包、统一转 UTF-8、默认繁转简，按播放器规范保存为 `<视频同名>.zh.srt`。
4. **零卡顿内置极速海报墙 + 原画直连播放**
   - 纯内网零外链 CDN，SQLite 轻量索引 + 浏览器本地缓存海报，数千部视频依然 60fps 秒滑。
   - 支持按 **演职员 / 制作方 / 标签 / 收藏 / 中字 / 发行日期 / 最近观看** 筛选，内置 **HTTP Range 原画流式播放器**（自动将 `.srt/.ass` 转为 WebVTT 挂载中文字幕，支持进度记忆续播），并支持一键唤起 **PotPlayer / VLC / IINA / Infuse / nPlayer** 零转码直播。
5. **智能重复检测 + qBittorrent / Transmission 不断种归档**
   - 自动识别同编号、同分盘的重复影片（绝不误判 `CD1/CD2` 多集文件），按「收藏 > U版/扩展版 > 中字 > 4K/1080P > 文件体积」推荐保留最优一份，支持手动切换保留项。
   - **三层不断种安全迁移**：
     - 自动检测 Linux 硬链接（`st_nlink > 1`），已硬链接副本直接安全归档；
     - 对接 **qBittorrent WebUI (`setLocation`)** 与 **Transmission RPC (`torrent-set-location`)**，由下载器自动迁移做种路径，**不断种、免校验**；
     - 自动识别多影片合集大包种子并保护跳过，防止破坏整包做种；归档目录（默认 `/media/重复`）自动从后续扫描中排除。
6. **可选访问密码保护**
   - 支持通过环境变量 `WEB_PASSWORD` 或界面设置开启 Web 登录密码保护，方便安全公网反代。

---

## 快速部署（Docker Compose）

支持 `linux/amd64` 与 `linux/arm64` 双架构。在极空间 / 群晖 / 飞牛等 NAS 的 Docker Compose 中粘贴：

```yaml
services:
  nas-media-manager:
    image: ghcr.io/fanfanfan1997525/nas-media-manager:latest
    container_name: nas-media-manager
    restart: unless-stopped
    # 推荐复用默认 bridge 网络，避免 Compose 新建虚拟网段与家庭局域网冲突
    network_mode: bridge
    ports:
      - "8765:8765"
    environment:
      - TZ=Asia/Shanghai
      # 可选：公网访问建议设置登录密码（局域网留空免密）
      - WEB_PASSWORD=
      # 可选：如需通过代理访问外部元数据或字幕站，改为 true 并填入代理地址
      - PROXY_ENABLED=false
      - APP_HTTP_PROXY=
      - APP_HTTPS_PROXY=
      - MEDIA_DIRS=/media
      - AUTO_SCRAPE_ON_SCAN=false
      - AUTO_SUBTITLE_ON_SCAN=false
    volumes:
      # 配置、数据库与播放记录持久化目录
      - /你的NAS路径/docker/nas-media-manager:/config
      # 本地媒体库根目录（原地整理，不移动原视频）
      - /你的NAS路径/media:/media
      # 可选：若希望极影视/Emby 完全不扫「重复」目录，可挂载同磁盘并列目录到 /duplicates
      # - /你的NAS路径/duplicates:/duplicates
```

启动后浏览器访问：`http://<你的NAS局域网IP>:8765`

---

## 首次配置指南

### 1. 配置自定义元数据源（可选）
本工具开箱即可完成本地媒体扫描、NFO/海报墙展示、网页播放与不断种去重。如需启用在线元数据补全：
1. 点击右上角 **「设置与认证 → 自定义元数据源」**；
2. 在 **「元数据源主站地址」** 填入您自行准备的、兼容标准 `/{ID}` 详情页（含 `a.bigImage`、`.info`、`.avatar-box` 等结构）与 `/search/{ID}` 检索页的合法站点域名（含 `https://`）；
3. 如目标站点要求 Cookie 鉴权或需走代理，在对应栏目填写后点击 **「连通测试」** 验证即可。

### 2. 配置中文字幕源（可选）
- **SubtitleCat**：免登录即可使用，支持多语种与中文翻译；
- **OpenSubtitles API v1**：前往 `https://www.opensubtitles.com` 免费申请 API Key 填入，接口非常稳定；
- **Assrt / SubHD**：按需填入 Token 或 Cookie 即可提升命中率。

### 3. 配置 qBittorrent / Transmission 不断种去重
1. 打开 **「设置与认证 → 去重与 qB/TR 对接」**；
2. 勾选启用 qBittorrent 和/或 Transmission，填写 NAS **局域网 IP + 端口**（容器桥接模式下请勿填 `127.0.0.1`）、账号密码，以及下载器容器内对应本容器 `/media` 的映射路径前缀；
3. 点击 **「保存并测试 qB / Transmission 连接」** 确认绿钩后，切换到顶部 **「♻️ 重复清理」** 即可直观查看每组重复的做种安全状态并一键无损归档。

### 4. 配合极空间「极影视」使用提示
- 在极影视的 **分类管理** 中，请将存放媒体库的分类类型设为 **「智能分类」**（不要设为「不匹配分类」，否则极影视会跳过所有本地 NFO 与海报读取）。

---

## 本地构建与离线导出（可选）

```powershell
# Windows (默认构建 linux/amd64，ARM 机型请加 -Platform linux/arm64)
.\scripts\build-and-export.ps1
```

```bash
# Linux / macOS
bash scripts/build-and-export.sh nas-media-manager latest linux/amd64
```

---

## 支持作者

如果这个工具帮你省下了整理媒体库和排查重复文件的时间，欢迎点一个 **Star ⭐** 支持！

如果愿意请作者喝杯咖啡，可以通过下方方式赞赏（完全自愿，感谢支持）：

| 微信赞赏 | 支付宝 |
| :---: | :---: |
| <img src="docs/sponsor-wechat.jpg" width="200" alt="微信赞赏码" /> | <img src="docs/sponsor-alipay.jpg" width="200" alt="支付宝收款码" /> |

---

## 免责声明与开源协议

- 本项目基于 [MIT License](LICENSE) 开源，仅供个人学习、研究与管理本地已合法拥有的数字媒体文件使用。
- 本项目**不内置、不提供、不存储、不传播**任何受版权保护或违规的影视内容、第三方站点地址或网络代理服务。
- 用户自行配置的任何第三方数据源、代理节点及本地媒体内容均由用户自行负责，请务必遵守所在国家与地区的法律法规。
