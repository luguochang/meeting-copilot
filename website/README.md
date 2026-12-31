# Talktrace Website

言迹 Talktrace 的独立静态官网，使用 Vite、React 和 TypeScript 构建。官网只展示产品信息、截图、文档和发布清单，不连接本地会议数据库，也不保存 AI 服务密钥。

## 本地开发

```bash
npm ci
npm run dev
```

## 构建与检查

```bash
npm run check
npm run preview
```

Vite 先打包浏览器资源，再用临时服务端入口和 StaticRouter 生成四个页面。只需发布 `dist/`，无需在线运行 Node.js 或浏览器。新增页面时同步更新 `src/App.tsx`、`src/content/metadata.ts`、`public/sitemap.xml` 和 `public/llms.txt`。

## 公开配置

```bash
VITE_TRIAL_URL=https://your-form.example
VITE_DEMO_URL=/#product-preview
```

`VITE_*` 会进入浏览器可见的 JavaScript，只能填写公开 URL，不能填写 API Key、数据库口令或其他密钥。

发布清单 `public/latest.json` 与兼容路径 `public/releases/latest.json` 内容一致。下载区会核对公开状态、平台、版本、大小、摘要格式和校验链接。首页、使用指南和更新日志的下载地址由 `src/content/site.ts` 依据 `package.json` 版本生成。Windows v1.2.1 便携 ZIP 约 74 MiB，语音模型约 128 MB，单独安装。默认 X-ASR 支持麦克风与电脑声音分轨转写和回放。官网构建不包含便携包或模型。上线前应先在 GitHub Release 上传 ZIP 和同名 `.sha256`，再验证正式链接。

## 内容位置

- 产品文案：`src/content/site.ts`
- 更新日志：`src/content/changelog.ts`
- 产品截图：`public/product/`
- 发布清单：`public/latest.json` 和 `public/releases/latest.json`
- 品牌资源：`public/brand/`

部署说明见 [DEPLOYMENT.md](DEPLOYMENT.md)。
