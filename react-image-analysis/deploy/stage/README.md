# Stage hosting (console-crm.stage.buildyn.com/image-analysis)

This console shares the CRM panel's stage distribution `E341JYN9MBF6OH` and bucket
`buildyn-crm-stage`. Jenkins deploys it to `s3://buildyn-crm-stage/image-analysis/`
(the `react-image-analysis` entry in `ssml-build-pipeline-lib`'s
`frontend_deploy_config.json`), and the panel excludes `image-analysis/*` from its
`s3 sync --delete` so neither deploy wipes the other.

Uploading the bundle is not enough on its own. The distribution's custom error
pages send 403/404 to `/index.html`, which is the **panel's** index.html at the
bucket root, so every client route under `/image-analysis/` renders the wrong app:

```
GET /image-analysis/index.html    -> this app          (a real S3 object)
GET /image-analysis/              -> the CRM panel     (404 -> root index.html)
GET /image-analysis/fraud/rules   -> the CRM panel     (404 -> root index.html)
```

[`console-router.cf.js`](./console-router.cf.js) fixes that at the viewer request:
extensionless paths under the prefix are rewritten to `/image-analysis/index.html`,
and bare `/image-analysis` is redirected to `/image-analysis/`.

## 1. Function

Check first: **Behaviors → Default (\*) → Function associations → Viewer request**.
Only one function is allowed per event. `console-router.cf.js` therefore also
carries react-buildyn-website's `www.stage.buildyn.com -> /website/` branch (its
own copy is `deploy/stage/host-router.cf.js` in that repo); if a *different*
function is attached, merge rather than replace, and keep the copies in step.

Run every CloudFront CLI call with `--region us-east-1`.

```bash
aws cloudfront create-function --name buildyn-stage-console-router \
  --function-config Comment="Route /image-analysis and www to their prefixes",Runtime="cloudfront-js-2.0" \
  --function-code fileb://react-image-analysis/deploy/stage/console-router.cf.js --region us-east-1
aws cloudfront publish-function --name buildyn-stage-console-router --if-match <ETag> --region us-east-1
```

Attach it to **Default (\*)** on the **Viewer request** event.

## 2. Drop what CloudFront already cached

The wrong HTML may be cached against these paths from before the function:

```bash
aws cloudfront create-invalidation --distribution-id E341JYN9MBF6OH \
  --paths '/image-analysis' '/image-analysis/*' --region us-east-1
```

## Verify

```bash
curl -sI https://console-crm.stage.buildyn.com/image-analysis      # 301 -> /image-analysis/
curl -s  https://console-crm.stage.buildyn.com/image-analysis/ | grep assets
                                                                   # /image-analysis/assets/... (this app)
curl -s  https://console-crm.stage.buildyn.com/image-analysis/fraud/rules | grep assets
                                                                   # same app, not /assets/... at the root
curl -sI https://console-crm.stage.buildyn.com                     # CRM panel, unchanged
```

The API this console calls is a separate deploy (`py-image-analysis/Jenkinsfile`)
and needs `py-image-analysis.api.stage.buildyn.com` resolving to its ALB target
group — that host is baked into the bundle as `VITE_FRAUD_API_BASE_URL`.
