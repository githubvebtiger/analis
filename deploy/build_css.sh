#!/bin/sh
# Пересобрать static/app.css после правок классов в шаблонах.
# Первый раз: cd deploy/tailwind && npm install --ignore-scripts
set -eu
cd "$(dirname "$0")/tailwind"
./node_modules/.bin/tailwindcss -c tailwind.config.js -i input.css -o ../../static/app.css --minify
