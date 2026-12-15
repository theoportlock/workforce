#!/bin/bash
set -eu
cd "$(dirname "$0")/frontend"
npm run build

# Keep the standalone editor loader compatible with Vite's hashed filenames.
node --input-type=module <<'JS'
import { readFileSync, writeFileSync } from 'node:fs';
const manifest = JSON.parse(readFileSync('dist/.vite/manifest.json', 'utf8'));
const { file, css } = manifest['index.html'];
const entry = { js: file, css: css[0] };
writeFileSync('dist/assets/manifest.json', JSON.stringify({ entry }, null, 2) + '\n');
JS

target=../workforce/web/static
mkdir -p "$target/assets"
rm -f "$target"/assets/*.js "$target"/assets/*.css
cp -R dist/* "$target/"
