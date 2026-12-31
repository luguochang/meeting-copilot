# 官网部署

官网是纯静态 Vite 应用，不需要常驻 Node.js 服务或数据库。

正式域名使用 `https://talktrace.codexai.club/`。旧域名 `https://meeting.codexai.club/` 仅作为迁移期兼容入口。根域名 `https://codexai.club/` 继续作为 AI 赞助商与中转服务地址，不应被官网静态文件覆盖。

## 构建

```bash
cd website
npm ci
npm run check
```

将 `dist/` 部署到支持 SPA 回退的静态托管平台。推荐 Node.js 22 构建环境，输出目录为 `website/dist`。

## Nginx 示例

预渲染路由应在 SPA 回退前命中对应的 `index.html`。用不带尾斜杠的规范地址直接访问，确认返回 200 和各自的标题、正文与 canonical。

```nginx
server {
    listen 80;
    server_name talktrace.codexai.club;
    root /var/www/meeting-copilot;
    index index.html;

    # 脚本缺失时返回 404，不能让终端把 SPA 首页当作脚本执行。
    location ~ ^/install\.(ps1|sh)$ {
        types { }
        default_type text/plain;
        charset utf-8;
        expires -1;
        try_files $uri =404;
    }

    location ^~ /models/ {
        types { application/octet-stream bz2; }
        default_type application/octet-stream;
        max_ranges 1;
        send_timeout 180s;
        try_files $uri =404;
    }

    location / {
        try_files $uri $uri/index.html /index.html;
    }

    location ~* \.(?:css|js|woff2|webp|png|ico)$ {
        expires 30d;
        add_header Cache-Control "public, immutable";
    }

    location ~ ^/(?:releases/)?latest\.json$ {
        expires -1;
        try_files $uri =404;
    }
}
```

正式环境应启用 HTTPS。发布前备份子站旧版本，切换静态目录时保留原有 `/models/` 镜像。切勿用只包含 dist 的目录覆盖模型。保留旧域名的兼容入口和根域的独立配置。

## 安装入口

将 `public/install.ps1` 和 `public/install.sh` 经 Vite 原样复制到站点根目录。两个脚本均使用无 BOM 的 UTF-8 和 LF 换行。上线后先通过 HTTPS 取回两份脚本，确认 HTTP 200、内容与已审核文件逐字节相同，再对外分享命令。不能向命令行返回 HTML、登录页或缓存中的旧脚本。

Windows 安装器只接受本仓库对应公开版本的 ZIP 与同名校验文件。升级时同步维护脚本内的版本摘要、模型压缩包和四个解压文件的摘要。macOS 预览入口从对应发布标签构建源码，发布前应在 Apple Silicon 上复核依赖、启动与停止。

## 下载清单

`public/latest.json` 和兼容路径 `public/releases/latest.json` 需逐字节一致。每次发版同时更新 `package.json`、锁文件和安装脚本。核对 Windows 条目的 `sizeBytes`、`sha256`、ZIP 和校验文件地址。两个清单路径都要返回 JSON 和 `Cache-Control: no-cache`。

Windows 便携版通过 GitHub Release 分发 ZIP 与校验文件，X-ASR 模型单独下载。上线前请核对 [第三方声明](THIRD_PARTY_NOTICES.md) 与随包 FFmpeg 的对应源码获取安排，并完成以下检查。

- 文件名、版本和平台正确
- HTTPS 地址可访问
- SHA-256 文件与便携 ZIP 一致
- 便携包已经过预期平台的解压、启动及转写验证
- GitHub Release 已创建且公开 URL 可实际下载
- 未发布平台保持不可用状态

## 上线检查

- 运行 `npm run check`。
- 检查桌面与手机布局、站内路由和外部链接。
- 确认 GitHub、CSDN 和 AI 赞助商链接正确。
- 确认页面与构建产物中没有密钥或本地路径。
- 检查 `robots.txt`、站点图标、Open Graph 图片和发布清单。
- 从正式域名实际下载一次公开文件并校验 SHA-256。
