# smibcoin.com website

Plain static site: `index.html`, `style.css`, `favicon.ico`, `img/`. No JavaScript, no
external fonts, trackers or CDNs (the page's Content-Security-Policy blocks them anyway).

Preview locally:

```bash
python3 -m http.server 8099 --bind 127.0.0.1 --directory ~/nexa/website
# then open http://127.0.0.1:8099/
```

Publishing (not done yet; owner's decision): any static host works, e.g. Porkbun's free
static hosting, Cloudflare Pages, Netlify, or GitHub Pages (needs a public repo or a paid
plan for a private one). Then point `smibcoin.com` DNS at the host and turn on HTTPS.
Mind the existing MX/SPF records for the email forwarding when changing DNS.

Before launch, update: the status line in the hero, the pool address/port in "Mining",
wallet download links and the genesis hash in "Wallet", and the launch date in the FAQ.
Images come from `contrib/smib-branding/logo-1024.png` (placeholder logo):
`convert logo-1024.png -resize 512x512 img/logo-512.png` (and 180x180 for
`img/apple-touch-icon.png`, `-define icon:auto-resize=48,32,16 favicon.ico`).
