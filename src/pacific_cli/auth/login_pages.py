"""The pages the browser lands on when it comes back to the CLI's loopback port.

They follow the Pacific app's sign-in screens (pacific-site's ``AuthPageShell``):
its off-white page, black type, grey secondary text, hairline borders, Roboto
and the Pacific wordmark, drawn inline so a page needs nothing from the server
it just signed in to. Roboto comes from Google Fonts, sent no referrer; the page
falls back to system fonts without it. Every byte is fixed text; nothing from
the callback is written into a page.
"""

from __future__ import annotations

_HEAD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; script-src 'unsafe-inline'">
<title>Pacific CLI</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Roboto:wght@400;500&family=Roboto+Mono&display=swap">
<style>
:root{--bg:#fdfdfc;--card:#fff;--text:#000;--muted:#82827c;--border:#e6e6e5;--code:#f6f6f5;--accent:#3562c8;--accent-soft:#eaf0fb;--danger:#b91c1c;--danger-soft:#fbeaea}
@media (prefers-color-scheme:dark){:root{--bg:#111110;--card:#1a1a19;--text:#f3f3f1;--muted:#a1a19b;--border:#2e2e2c;--code:#232321;--accent:#86a6f2;--accent-soft:#1d2740;--danger:#f08a8a;--danger-soft:#3a1d1d}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:40px 16px;background:var(--bg);color:var(--text);font:14px/1.5 Roboto,system-ui,-apple-system,"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}
main{width:100%;max-width:560px;display:flex;flex-direction:column;align-items:center;gap:28px}
.wordmark{width:132px;height:auto;color:var(--text)}
.card{width:100%;background:var(--card);border:1px solid var(--border);border-radius:8px;padding:36px 28px 28px;box-shadow:0 1px 2px rgba(0,0,0,.04),0 8px 24px rgba(0,0,0,.04)}
.badge{width:44px;height:44px;margin:0 auto 20px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:var(--accent-soft);color:var(--accent)}
.badge.failed{background:var(--danger-soft);color:var(--danger)}
h1{margin:0;text-align:center;font-size:28px;font-weight:400;line-height:1.1;letter-spacing:-.56px}
.lede{margin:10px 0 0;text-align:center;color:var(--muted)}
.next{margin:28px 0 0;padding:24px 0 0;border-top:1px solid var(--border);list-style:none;display:flex;flex-direction:column;gap:16px}
.label{margin:0 0 -4px;font-size:12px;font-weight:500;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.next li{display:flex;flex-direction:column;gap:6px}
.cmd{display:flex;align-items:center;gap:8px;padding:4px 4px 4px 12px;border:1px solid var(--border);border-radius:4px;background:var(--code)}
code{flex:1;min-width:0;overflow-x:auto;white-space:nowrap;font:12.5px/2 "Roboto Mono",ui-monospace,SFMono-Regular,Menlo,monospace;user-select:all}
code::before{content:"$ ";color:var(--muted);user-select:none}
button{flex:none;min-width:60px;padding:5px 10px;border:1px solid var(--border);border-radius:4px;background:var(--card);color:var(--text);font:inherit;font-size:12px;cursor:pointer;transition:border-color .15s}
button:hover{border-color:var(--muted)}
.fine{margin:0;text-align:center;font-size:12px;color:var(--muted)}
.fine code{font-size:12px;user-select:text}
.fine code::before{content:none}
@media (max-width:480px){.card{padding:28px 18px 20px}code{white-space:normal;overflow-wrap:anywhere;line-height:1.6;padding:4px 0}}
</style>
</head>
<body>
<main>
<svg class="wordmark" viewBox="0 0 106 17" role="img" aria-label="Pacific" fill="currentColor" xmlns="http://www.w3.org/2000/svg"><path d="M0 16.2733V8.724C2.12136 8.724 3.02917 7.9049 4.88064 6.05532C6.93972 3.99624 9.76128 1.17468 15.0986 1.17468V8.724C12.9773 8.724 12.0695 9.5431 10.218 11.3927C8.15893 13.4518 5.33737 16.2733 0 16.2733Z"/><path d="M15.0986 16.2734V8.72412C17.22 8.72412 18.1278 7.90502 19.9793 6.05544C22.0384 3.99636 24.8599 1.1748 30.1973 1.1748V8.72412C28.0759 8.72412 27.1681 9.54322 25.3166 11.3928C23.2576 13.4519 20.436 16.2734 15.0986 16.2734Z"/><path d="M103.369 12.2393H106C105.419 14.6551 103.241 16.3801 100.521 16.3801C97.3733 16.3801 94.8707 13.9002 94.8707 10.771C94.8707 7.6418 97.3733 5.16373 100.521 5.16373C103.239 5.16373 105.419 6.88875 106 9.30453H103.369C102.873 8.1174 101.818 7.47194 100.521 7.47194C98.7322 7.47194 97.3733 8.91763 97.3733 10.771C97.3733 12.6244 98.7322 14.0719 100.521 14.0719C101.818 14.0719 102.873 13.4246 103.369 12.2374V12.2393ZM51.9623 6.13571C51.9623 9.34983 49.505 11.1164 46.8287 11.1164H44.1751V16.2726H41.5234V1.17392H46.8287C49.505 1.17392 51.9623 2.94234 51.9623 6.13571ZM49.3087 6.13571C49.3087 4.53902 48.231 3.56894 46.6551 3.56894H44.1733V8.72512H46.6551C48.2291 8.72512 49.3087 7.75504 49.3087 6.13759V6.13571ZM61.1555 5.2732H63.658V16.2726H61.1555V14.6325C60.3156 15.7328 59.0643 16.3801 57.5337 16.3801C54.5989 16.3801 52.4209 13.9851 52.4209 10.771C52.4209 7.55687 54.5989 5.16373 57.5337 5.16373C59.0643 5.16373 60.3156 5.81109 61.1555 6.90951V5.27131V5.2732ZM61.1555 10.7729C61.1555 8.91763 59.84 7.47383 58.0281 7.47383C56.2163 7.47383 54.9216 8.89687 54.9216 10.7729C54.9216 12.6489 56.2597 14.0738 58.0281 14.0738C59.7966 14.0738 61.1555 12.6281 61.1555 10.7729ZM70.9111 7.47383C72.2077 7.47383 73.2646 8.12118 73.759 9.30642H76.3919C75.8087 6.89064 73.6307 5.16562 70.9129 5.16562C67.7649 5.16562 65.2623 7.64557 65.2623 10.7729C65.2623 13.9002 67.7649 16.382 70.9129 16.382C73.6307 16.382 75.8106 14.657 76.3919 12.2412H73.759C73.2646 13.4283 72.2077 14.0757 70.9111 14.0757C69.1219 14.0757 67.763 12.63 67.763 10.7748C67.763 8.91952 69.1219 7.47571 70.9111 7.47571V7.47383ZM77.7338 16.2726H80.2364V5.2732H77.7338V16.2726ZM86.0607 5.2732V3.90677C86.0607 2.62527 86.9364 2.32519 87.597 2.32519C88.0669 2.32519 88.3443 2.38936 88.4934 2.43277V0.318956C88.3236 0.232139 87.8121 0.103801 87.1931 0.103801C85.0547 0.103801 83.5618 1.51364 83.5618 3.84072V5.27131H81.6198V7.62292H83.5618V16.2707H86.0625V7.62292H90.7847V16.2707H93.2873V5.27131H86.0607V5.2732ZM92.036 0C91.1602 0 90.4336 0.724733 90.4336 1.6231C90.4336 2.52147 91.1602 3.22545 92.036 3.22545C92.9117 3.22545 93.6591 2.51958 93.6591 1.6231C93.6591 0.72662 92.9324 0 92.036 0ZM78.9851 0C78.1093 0 77.3846 0.724733 77.3846 1.6231C77.3846 2.52147 78.1112 3.22545 78.9851 3.22545C79.8589 3.22545 80.6082 2.51958 80.6082 1.6231C80.6082 0.72662 79.8815 0 78.9851 0Z"/></svg>
<div class="card">
"""

_TAIL = """</div>
<p class="fine">Every command: <code>pacific --help</code></p>
</main>
<script>
document.querySelectorAll(".cmd button").forEach(function (button) {
  button.addEventListener("click", function () {
    var text = button.previousElementSibling.textContent;
    navigator.clipboard.writeText(text).then(function () {
      button.textContent = "Copied";
      setTimeout(function () { button.textContent = "Copy"; }, 1500);
    }).catch(function () {
      button.textContent = "Copy failed \u2014 select text";
    });
  });
});
</script>
</body>
</html>
"""

_CHECK_ICON = '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>'
_CROSS_ICON = '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>'

PACIFIC_CLI_LOGIN_SUCCESS_PAGE = f"""{_HEAD}<div class="badge">{_CHECK_ICON}</div>
<h1>You&rsquo;re signed in</h1>
<p class="lede">Your terminal has the session. You can close this tab.</p>
<ul class="next">
<li class="label">Next, try</li>
<li>Copy the sample documents into ./pacific-samples
<div class="cmd"><code>pacific samples copy</code><button type="button">Copy</button></div></li>
<li>Upload them and wait until they&rsquo;re searchable
<div class="cmd"><code>pacific documents upload pacific-samples/*.pdf --wait</code><button type="button">Copy</button></div></li>
<li>Search what you can read
<div class="cmd"><code>pacific search "Helios Ridge Q3 update"</code><button type="button">Copy</button></div></li>
</ul>
{_TAIL}"""

PACIFIC_CLI_LOGIN_FAILURE_PAGE = f"""{_HEAD}<div class="badge failed">{_CROSS_ICON}</div>
<h1>Sign-in didn&rsquo;t complete</h1>
<p class="lede">Your terminal says why. Close this tab and sign in again.</p>
<ul class="next">
<li class="label">Try again</li>
<li><div class="cmd"><code>pacific auth login</code><button type="button">Copy</button></div></li>
</ul>
{_TAIL}"""
