# Vendored browser libraries

Third-party scripts are served from this folder instead of a public CDN, so the
dashboard does not depend on an outside host and cannot silently receive a new
library version.

| File | Package | Version | Source | License |
| --- | --- | --- | --- | --- |
| `supabase-js-2.121.0.umd.js` | `@supabase/supabase-js` | 2.121.0 | `dist/umd/supabase.js` from the npm package | MIT (`supabase-js.LICENSE`) |

SHA-384 of `supabase-js-2.121.0.umd.js`:
`sha384-8iyj9fdzaHyaEbnrpV+/XO7DfQDpyCLUCXjvf8ZUSCdo2V6Tl2aFEkgp+PKsaN+p`

## Updating

1. `npm pack @supabase/supabase-js@<version>` and copy `package/dist/umd/supabase.js`
   here under a file name that carries the version.
2. Update the `<script>` tag in `control_api/dashboard.html`, this table and the hash.
3. Delete the previous file and run the test suite.
