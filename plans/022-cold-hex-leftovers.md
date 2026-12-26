# 022 — Остатки холодных цветов в CSS и маркер раскрывашек скриптов

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: `templates/base.html` (`.nav-link:hover`, `.footer`, `.empty-state`).
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **US-004** (hard), **US-010** (hard, удаление по всему продукту), **J-12** (hard) · judgement · повторный аудит 2026-11-03.

## Проблема

План 017 (вариант A) перекрасил шкалы Tailwind `slate`/`blue` в тёплые токены, но захардкоженные hex в `<style>` остались холодными (Tailwind slate/indigo):

- `templates/base.html` `.nav-link:hover { color: #1e40af; }`, а пункты меню при этом уже `hover:text-slate-900` / `hover:text-blue-800`;
- `templates/base.html` `.footer { color: #64748b; }`;
- `templates/base.html` `.empty-state { border: 1px dashed #cbd5e1; … }`, `.empty-state .empty-ic { background: #f1f5f9; color: #94a3b8; }`;
- `templates/dashboard.html` `.ai-spinner { border: 2.5px solid #c7d2fe; border-top-color: #4f46e5; }` (индиго, не `--primary`);
- `templates/methodology.html`, блок `<style>`: `#334155`, `#0f172a`, `#f1f5f9`, `#e2e8f0`, `#f8fafc`, `#475569`, `#fef9c3`; у `.mth-tab.active` тень на `rgba(15,23,42,…)`.

J-12: на `/admin/scripts` пункты `<details>` показывают системный треугольник ▶ (`admin_scripts.html`, `<summary class="cursor-pointer font-semibold">`), а все остальные раскрывашки продукта используют шеврон справа с поворотом (`dashboard.html`: `.rp-full summary .chev`).

## Цель

| Было | Стало |
|---|---|
| `#1e40af` | `var(--primary-700)` |
| `#64748b`, `#475569`, `#94a3b8` | `var(--muted)` |
| `#cbd5e1` | `#D9D6CE` (slate-300 из конфига) |
| `#f1f5f9`, `#f8fafc` | `#EFEDE7` / `#FAF9F6` |
| `#e2e8f0` | `var(--line)` |
| `#334155` | `#33373F` |
| `#0f172a` | `var(--ink)` |
| `#c7d2fe` / `#4f46e5` | `#C9D3F5` / `var(--primary)` |
| `#fef9c3` (подсветка якоря) | `#FBEFD9` (как `.alert-warn`) |
| `rgba(15,23,42,…)` | `rgba(23,25,30,…)` |

`pre` в методичке (`background: #0f172a; color: #e2e8f0`) → `background: var(--ink); color: #EFEDE7`.

## Шаги

1. Заменить значения по таблице в `templates/base.html`, `templates/dashboard.html` (только `.ai-spinner`), `templates/methodology.html` (только блок `<style>`).
2. `admin_scripts.html`: в `summary` добавить `list-none flex items-center justify-between gap-3` и в конец `<span class="chev" aria-hidden="true"><i data-lucide="chevron-down" class="w-4 h-4"></i></span>`; в блок `<style>` (или `base.html`) добавить
   `details > summary.list-none::-webkit-details-marker { display: none; } details[open] > summary .chev { transform: rotate(180deg); } summary .chev { display: inline-flex; transition: transform .15s ease; }`.

## Границы

Цвета статусов (`.alert-*`, `.btn-danger`, чипы фаз) и шкалы в `tailwind.config` не трогать.

## Проверка

`grep -nE "#(1e40af|64748b|cbd5e1|f1f5f9|94a3b8|334155|0f172a|e2e8f0|f8fafc|475569|c7d2fe|4f46e5|fef9c3)" templates/` пусто. Глазами: `/methodology` (текст, таблицы, вкладки, `pre`), пустые состояния в `/my` у нового оператора, подвал, спиннер «ИИ пишет…», `/admin/scripts` (шеврон поворачивается).
