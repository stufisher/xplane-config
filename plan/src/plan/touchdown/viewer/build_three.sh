#!/bin/sh
# Rebuilds three.bundle.min.js: three + OrbitControls as one classic script
# exposing window.THREE, inlined into the replay page so it needs no network.
set -e
VERSION=0.187.0
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(mktemp -d)
cd "$WORK"
npm init -y >/dev/null
npm i --silent "three@$VERSION" esbuild@0.24.2
printf "export * from 'three';\nexport { OrbitControls } from 'three/addons/controls/OrbitControls.js';\n" > entry.js
npx esbuild entry.js --bundle --minify --format=iife --global-name=THREE \
  --legal-comments=none --outfile=bundle.js
{
  echo "/* three.js $VERSION + OrbitControls, MIT License, Copyright (c) 2010-2026 three.js authors. Built by build_three.sh. */"
  cat bundle.js
} > "$HERE/three.bundle.min.js"
cp node_modules/three/LICENSE "$HERE/THREE_LICENSE"
echo "wrote $HERE/three.bundle.min.js"
