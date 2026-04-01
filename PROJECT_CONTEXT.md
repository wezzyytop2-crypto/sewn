# sewn.network — Fashion Visual Search Engine

## Что это
Поисковик одежды по визуальному сходству силуэта/кроя. Пользователь загружает фото одежды → система находит похожие товары из базы по форме, крою и стилю.

**Домен:** search.sewn.network

## Дизайн
Эстетика Apple: чистый минимализм, много воздуха, premium feel, плавные анимации, типографика как основной дизайн-элемент.

## Стек

### Backend (работает)
- **FastAPI** — API сервер (`/home/fashion-search/app/`)
- **Qdrant** — векторная база данных для поиска по эмбеддингам
- **OpenCLIP ViT-L-14** — модель для извлечения визуальных эмбеддингов (768-dim)
- **DINO + SAM2** — сегментация и кроп одежды с фото
- **PostgreSQL** — каталог товаров
- **Cloudflare Tunnel** — доступ к серверу
- **Nginx** — reverse proxy
- Сервер: Ubuntu Linux

### ML Pipeline
- Кропы одежды: 332,686 товаров (webp, сегментированные)
- CLIP эмбеддинги: 332,686 векторов (768-dim, 577MB)
- MLP классификаторы: cut, style, length, pattern, material_look
- Обучающие данные: 8,146 Haiku-размеченных лейблов (цель: 28-30k)
- Цвета: извлечены K-means для всех кропов

### Фронтенд (нужно сделать)
- Сейчас: простой HTML шаблон (`app/templates/beta.html`)
- Нужно: полноценный веб-интерфейс

## API Endpoints

```
POST /api/search         — визуальный поиск по загруженному фото
  params: file, top_k, category, brand_hint, price_min, price_max
  returns: { results: [{product_id, score, name, brand, price, image_url, ...}] }

POST /search/text        — текстовый поиск
GET  /api/categories     — список категорий для фильтрации
GET  /api/proxy-image    — проксирование картинок (CORS)
GET  /health             — health check
```

## База данных товаров

**332,686 товаров** из 90+ магазинов/брендов:
- Grailed (69k), StockX (55k), Feature (23k), Kith (22k), Browns (20k)
- Adidas, Nike, H&M, Uniqlo, Rick Owens, Bape, Palace, Stüssy...
- Luxury: Lemaire, Sacai, JW Anderson, Isabel Marant, Coperni
- Streetwear: Corteiz, Brain Dead, A Cold Wall, Daily Paper

### Метаданные на каждый товар
- **category**: tshirt, hoodie, sneakers, jeans, jacket... (56 типов)
- **cut**: oversized, fitted, straight, wide_leg, skinny, baggy... (25 типов)
- **style**: casual, minimalist, streetwear, sporty, techwear, vintage... (15 типов)
- **length**: cropped, regular, full_length, ankle, knee... (19 типов)
- **pattern**: solid, graphic, logo_print, striped, plaid, camo... (13 типов)
- **material_look**: cotton, denim, leather, nylon, knit, wool... (22 типа)
- **colors**: 3 доминантных цвета (30+ named colors)
- **rise** (для штанов): high_rise, mid_rise, low_rise
- **brand, price, image_url, product_url**

## Поисковая логика
1. Пользователь загружает фото
2. DINO + SAM2 сегментирует одежду
3. CLIP извлекает вектор 768-dim
4. Qdrant ищет ближайшие векторы (cosine similarity)
5. Фильтрация по метаданным (категория, бренд, цена)
6. Reranking результатов

## Что осталось до беты
- [ ] Ещё 3-4 раунда Haiku лейблинга (до 28-30k)
- [ ] Fine-tune CLIP на fashion данных (GPU, ~$6-8)
- [ ] Пересчитать эмбеддинги fine-tuned моделью
- [ ] Загрузить в Qdrant с метаданными
- [ ] Веб-интерфейс (фронтенд)
- [ ] Бета-тест (100 запросов)
