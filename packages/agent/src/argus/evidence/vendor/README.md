# Vendored browser audit assets

`axe-core-4.14.1.min.js` is the minified distribution of axe-core 4.14.1. The file is pinned locally so audits work without runtime package downloads. Its SHA-256 is `29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c`.

The axe-core distribution is licensed under MPL-2.0. See `LICENSE.axe-core-4.14.1`. Third-party license notices shipped with the distribution are preserved in `LICENSE-THIRD-PARTY.axe-core-4.14.1.txt`.

When updating the asset, update `AXE_CORE_VERSION`, this hash, and the audit fixtures together. The runtime rejects a loaded version that differs from the pinned version.
