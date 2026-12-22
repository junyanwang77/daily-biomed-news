// Public Cloudflare Web Analytics site token for biomed.junyanwang77.com.
// Set to an empty string to disable reporting (takes effect after Pages deploy and cache expiry, ~10-15 min).
const siteToken = 'b1dd68a4fa9e4f35a7b70f7e555ec8aa';

if (
  location.origin === 'https://biomed.junyanwang77.com' &&
  siteToken &&
  !document.querySelector('script[data-cf-beacon]')
) {
  const beacon = document.createElement('script');
  beacon.type = 'module';
  beacon.async = true;
  beacon.src = 'https://static.cloudflareinsights.com/beacon.min.js';
  beacon.dataset.cfBeacon = JSON.stringify({ token: siteToken });
  document.body.append(beacon);
}
