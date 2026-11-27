# smibcoin.com website

Plain static site: `index.html`, `style.css`, `favicon.ico`, `img/`. No JavaScript, no
external fonts, trackers or CDNs (the page's Content-Security-Policy blocks them anyway).

Preview locally:

```bash
python3 -m http.server 8099 --bind 127.0.0.1 --directory ~/nexa/website
# then open http://127.0.0.1:8099/
```

## Where it is hosted (since 2026-11-27)

- **Cloudflare Pages**, free plan, account the project email (see https://www.smibcoin.com), project **`smibcoin`**
  (direct upload, not connected to GitHub). Served at https://www.smibcoin.com and
  https://smibcoin.pages.dev.
- **DNS stays at Porkbun** (Porkbun nameservers):
  - `www` CNAME `smibcoin.pages.dev` (Cloudflare issues the HTTPS certificate for www).
  - `smibcoin.com` (root): Porkbun **URL forward**, permanent 301, path included, **no wildcard**,
    to `https://www.smibcoin.com`. (A wildcard forward would also grab `www`.) The root A
    records 207.207.210.x are Porkbun's forwarding servers: leave them.
  - Email: `MX 10 fwd1.porkbun.com`, `MX 20 fwd2.porkbun.com`, `TXT v=spf1 include:_spf.porkbun.com ~all`. Don't touch.
- Why not Porkbun hosting: its free option is only "Link in Bio"; Static Hosting is ~$30/yr and its
  terms warn that crypto "mining / minting" sites may get blocked.
- Why not the bare domain on Cloudflare: Pages only serves an apex domain whose DNS is on
  Cloudflare; moving DNS would have meant re-doing the email records.

## Updating the site

1. Edit `index.html` / `style.css` here, preview locally, commit and push.
2. Zip the site files (not this README) with `index.html` at the top level of the zip.
3. Cloudflare dashboard → Workers & Pages → `smibcoin` → **Create deployment** → upload the zip.
   The new version is live in under a minute; old versions stay listed under Deployments
   and can be rolled back.

Before launch, update: the status line in the hero, the pool address/port in "Mining",
wallet download links and the genesis hash in "Wallet", and the launch date in the FAQ.
Images come from `contrib/smib-branding/logo-1024.png` (placeholder logo):
`convert logo-1024.png -resize 512x512 img/logo-512.png` (and 180x180 for
`img/apple-touch-icon.png`, `-define icon:auto-resize=48,32,16 favicon.ico`).
