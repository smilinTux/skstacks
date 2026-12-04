# skpdf: PDF toolkit

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Stirling-PDF `3.5.0` (MIT core; proprietary directories under the Stirling PDF User License) |
| **Runner-up** | BentoPDF |
| **Role** | [`v1/ansible/optional/skpdf`](../../v1/ansible/optional/skpdf/) (documented in the [service catalog](../v1-service-catalog.md#skpdf)) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A browser toolbox for everyday PDF jobs: merge, split, reorder, compress,
convert to and from office formats, OCR scanned pages, redact, sign, add
passwords and watermarks. Anyone in the estate uses it, so documents never
leave for an online PDF site. It replaces iLovePDF, Smallpdf and Adobe
Acrobat for routine work.

## What we required

- **Breadth**: the common operations, including OCR and office conversion,
  in one place.
- **Private**: files processed on our hardware, nothing sent to a vendor.
- **SSO**: behind sksso forward auth (the tool has no users we care about),
  optionally native OIDC.
- **License**: OSI open source for the features we use; limits of a free
  tier called out.
- **Swarm fit**: one stateless-ish container.
- **API** for automation is a bonus.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Stirling-PDF | MIT core; `app/proprietary`, `engine/` and SaaS directories under a commercial license; Free, Team and Enterprise plans | Heavy: 2.3 GB image, about 1.2 GiB RAM at idle in our test (Java, LibreOffice, OCR) | OAuth2/OIDC on the free plan; SAML is Enterprise | Biggest tool set (60+ operations), OCR, office conversion, signing with certificates, a REST API; very popular and very active | Open core with a growing paid surface; the free plan caps at 5 users and a monthly allowance of 1,000 "units" for automation, AI and API calls; heavy for a toolbox | **Pick** |
| BentoPDF | AGPL-3.0, or a paid commercial license | Static site; all processing in the browser (WebAssembly); tiny server | Put it behind forward auth | Files never leave the user's device; trivial to host; no accounts or plans | Limited by the browser: no server-side OCR at scale, heavy jobs depend on the client machine; younger project (v2.8.12, 2026-11-19) | Runner-up |
| Gotenberg | MIT | Chromium plus LibreOffice in one container, API only | n/a (internal service) | Rock-solid HTML, URL and office to PDF conversion for other services | No UI; conversion and merge only, not a toolbox for people | Considered: a building block for apps, not this slot |
| Nextcloud PDF features | AGPL-3.0 | None extra on an estate running [skhub](./skhub.md) | Nextcloud login | PDF viewer in Files, Collabora export to PDF, the Workflow PDF converter app | No merge, split, OCR or redaction toolbox | Considered: covers viewing, not editing |

## Why the pick

1. **It does nearly every PDF job** people ask for, including OCR and office
   conversion that a browser-only tool cannot do well.
2. **Private by deployment.** Files go only to our container.
3. **Simple to gate.** No login of its own in our setup; sksso forward auth
   decides who reaches it (`SSO_MIDDLEWARE`), and native OIDC is available.
4. **An API** for automation flows.

Honest weaknesses: the license direction is the risk. Since v2 and v3 the
company has moved features into proprietary directories and plans, the free
plan now has a user cap and a processing allowance, and the "MIT" label on
the repository covers less than it used to. It is also by far the heaviest
"small tool" in the catalog.

## When we would switch

BentoPDF, if a feature people use daily moves behind a paid plan, if the free
plan's limits start applying to ordinary web use with login off, or if the
footprint matters on a small node. Keep Gotenberg in mind for any service
that needs server-side conversion without a UI.

## Screenshots

![Stirling-PDF tool list](img/skpdf/stirling-pdf-tools.webp)

Our local test instance, `frooodle/s-pdf:3.5.0` with login disabled, no files loaded.

## Sources

- Stirling-PDF: <https://github.com/Stirling-Tools/Stirling-PDF> (v3.5.0, 2026-11-22), license <https://github.com/Stirling-Tools/Stirling-PDF/blob/main/LICENSE>, plans and limits <https://docs.stirlingpdf.com/Server/Licensing/Plans-and-Licences/>, pricing <https://stirlingpdf.com/pricing>
- BentoPDF: <https://github.com/alam00000/bentopdf> (v2.8.12, 2026-11-19), <https://bentopdf.com/>
- Gotenberg: <https://github.com/gotenberg/gotenberg> (v9.12.0, 2026-12-03), <https://gotenberg.dev/>
- Nextcloud Workflow PDF converter: <https://apps.nextcloud.com/apps/workflow_pdf_converter>
