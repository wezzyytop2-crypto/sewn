# SEWN Frontend — Что сделано (2026-03-30)

## Файл
`app/templates/beta.html` — единый HTML файл (CSS + JS inline), серверится через FastAPI Jinja2 на `/`.

## Дизайн
Референсы: Mobbin, Glaze, trymirai, lovart.ai. Эстетика Apple: чистый минимализм, много воздуха, Inter font, light/dark mode.

## Структура страницы

### 1. Sticky Nav (blur on scroll)
- Логотип SEWN + ссылки "How It Works", "Contact"
- При скролле > 60px: `backdrop-filter: blur(24px)` + тонкая граница

### 2. Hero (100vh)
- **Заголовок**: "See something **you love?**" — word-by-word reveal анимация (каждое слово выезжает снизу через overflow:hidden маску)
- **Сабтайтл**: "Upload a photo. We'll find similar [items] from 300+ brands." — `[items]` морфится каждые 2.6с (items → jackets → sneakers → bags → hoodies → dresses → shoes)
- **Поисковый бокс** (комбинированный, прямо в hero):
  - Текстовый инпут: "Describe what you're looking for..." + кнопка поиска (стрелка)
  - Разделитель
  - Строка загрузки фото: "Upload a photo or drag & drop" с иконкой
  - При загрузке фото — превью с кнопкой удаления (x)
  - Drag & drop на весь бокс
  - Enter в текстовом поле → поиск
  - Приоритет: если есть фото → image search (`POST /api/search`), иначе text search (`POST /search/text`)
- **Gradient orbs**: два размытых цветных круга плавают в фоне (CSS animation, 18-22s cycle)
- **Scroll indicator**: "scroll" + пульсирующая линия внизу

### 3. Results (ниже hero, появляется после поиска)
- Loading spinner
- Грид карточек (auto-fill, minmax 230px)
- Карточки: анимация появления (`cardIn` keyframes) со стаггером 70ms
- Hover: поднимается вверх -4px + тень + zoom на картинке
- "Show more" пагинация (12 штук за раз)

### 4. Stats (scroll reveal)
- 332K+ Products / 300+ Brands / 56 Categories
- **Counter animation**: числа считают от 0 до цели (ease-out cubic, 1.4s) при появлении в viewport
- Reveal direction: `reveal-scale` (scale 0.9 → 1)

### 5. Brand Marquee (scroll reveal)
- 29 брендов, бесконечная горизонтальная прокрутка (3 копии track, CSS animation 50s)
- Пауза при hover

### 6. How It Works (scroll reveal)
- 3 шага в гриде: Upload → We find matches → Shop the look
- Label "How It Works" анимируется слева (`reveal-left`)
- Шаги со стаггером (reveal-d1, d2, d3)

### 7. Subpages
- How It Works (детальная), Privacy, Terms, Affiliate Disclosure, Contact
- Переключаются через JS `showPage()`, скрывают main и показывают нужный `page-section`

### 8. Footer
- Ссылки + © 2026 SEWN

## Анимации (полный список)
1. **Word reveal** — hero H1, каждое слово translateY(110%) → 0 через overflow:hidden
2. **Gradient orbs** — два blob'а плавают в hero фоне
3. **Morphing text** — слово в сабтайтле меняется с fade up/down
4. **Scroll progress bar** — тонкая линия вверху страницы, растёт при скролле
5. **Scroll reveal** — IntersectionObserver, 4 направления: up (default), left, right, scale
6. **Stagger delays** — reveal-d1..d4 (0.1s шаг)
7. **Counter animation** — числа в stats считают от 0 (requestAnimationFrame)
8. **Brand marquee** — бесконечная горизонтальная прокрутка
9. **Card entrance** — cardIn keyframes со стаггером
10. **Card hover** — translateY(-4px) + shadow + image scale(1.03)
11. **Search box glow** — при hover/focus: цветные тени (glow-1, glow-2)
12. **Upload icon bounce** — translateY(-2px) при hover
13. **Scroll hint pulse** — пульсирующая линия внизу hero
14. **Nav blur** — backdrop-filter появляется при скролле

## CSS Tokens
```
Light:  --bg: #fff, --text: #0a0a0a, --border: #e5e5e5, --accent: #0a0a0a
Dark:   --bg: #0a0a0a, --text: #fafafa, --border: #262626, --accent: #fafafa
Glow:   --glow-1: rgba(120,119,198,0.12), --glow-2: rgba(255,150,200,0.10)
Easing: --ease: cubic-bezier(0.16,1,0.3,1), --ease-out: cubic-bezier(0.33,1,0.68,1)
```

## API интеграция
- `POST /api/search` — image search (FormData с file, query param top_k=30)
- `POST /search/text?query=...&top_k=30` — text search
- `GET /api/proxy-image?url=...` — проксирование картинок (CORS)
- Результаты: `{ results: [{url, image_url, name, brand, price, original_price, source, image_local}] }`

## Responsive
- 768px: hero min-height 100svh, grid 2 колонки, hiw-grid 1 колонка
- 480px: stats вертикально, upload zone компактнее

## Что НЕ сделано / можно улучшить
- Фильтры (категория, бренд, цена) — API поддерживает, UI нет
- Текстовый + фото поиск одновременно (сейчас приоритет фото)
- Сохранение истории поисков
- Skeleton loading для карточек
- SEO мета-теги для подстраниц
- PWA / service worker
- Analytics интеграция
