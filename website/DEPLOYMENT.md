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

```nginx
server {
    listen 80;
    server_name talktrace.codexai.club;
    root /var/www/meeting-copilot;
    index index.html;

    location / {
        try_files $uri $uri/ /index.html;
    }

    location ~* \.(?:css|js|woff2|webp|png|ico)$ {
        expires 30d;
        add_header Cache-Control "public, immutable";
    }

    location = /releases/latest.json {
        expires -1;
        add_header Cache-Control "no-cache";
    }
}
```

正式环境应启用 HTTPS。

## 下载清单

`public/releases/latest.json` 记录平台、版本、签名状态和下载地址。下载区会核对公开状态及 URL。请同步更新 `src/content/site.ts` 中供站头、首屏和文档使用的直链，确认版本、ZIP 与校验文件地址一致。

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
