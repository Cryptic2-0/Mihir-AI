// CloudFront Function (runtime: cloudfront-js-2.0) — viewer request, stage.
//
// One distribution (E341JYN9MBF6OH) and one bucket (buildyn-crm-stage) serve
// several apps, and CloudFront allows exactly ONE function per event — so this
// file is the whole viewer-request logic for that distribution, not only this
// console's share of it:
//
//   console-crm.stage.buildyn.com/                -> bucket root       (buildyn-crm-panel)
//   console-crm.stage.buildyn.com/image-analysis/ -> /image-analysis/  (this app)
//   www.stage.buildyn.com/                        -> /website/         (react-buildyn-website)
//
// The last branch is react-buildyn-website's deploy/stage/host-router.cf.js,
// repeated here because attaching that file on its own would drop the
// /image-analysis rewrite, and attaching only the rewrite would drop the
// microsite. Whichever is attached has to carry both; keep the two in step.
//
// WHY a rewrite is needed at all: the distribution's custom error pages send
// 403/404 to /index.html, which is the PANEL's index.html at the bucket root. A
// hard refresh of /image-analysis/fraud/rules asks S3 for a key that does not
// exist, so without this it 404s into the panel and the wrong app renders — which
// is exactly what https://console-crm.stage.buildyn.com/image-analysis/fraud/rules
// does today. Rewriting to this app's own index.html means S3 finds a real
// object and the error fallback never runs. The React router then matches the
// path against its basename (/image-analysis, from Vite's `base`).

function handler(event) {
    var request = event.request;
    var host = (request.headers.host && request.headers.host.value || '').toLowerCase();
    var uri = request.uri;

    // The microsite is chosen by Host header, and lives under /website/.
    if (host === 'www.stage.buildyn.com') {
        request.uri = hasExtension(uri) ? '/website' + uri : '/website/index.html';
        return request;
    }

    // Bare /image-analysis -> /image-analysis/. Without the trailing slash the
    // browser resolves the page's relative URLs against the domain root.
    if (uri === '/image-analysis') {
        return {
            statusCode: 301,
            statusDescription: 'Moved Permanently',
            headers: { location: { value: '/image-analysis/' } }
        };
    }

    // A real file (a hashed asset, a favicon) is served as it is; anything else
    // under the prefix is a client route and gets this app's own index.html.
    // NOT per-route index.html files — there is one index.html for the app.
    if (uri.startsWith('/image-analysis/') && !hasExtension(uri)) {
        request.uri = '/image-analysis/index.html';
    }

    return request;
}

// A dot in the last path segment means a file rather than a client route.
function hasExtension(uri) {
    return uri.substring(uri.lastIndexOf('/') + 1).indexOf('.') !== -1;
}
