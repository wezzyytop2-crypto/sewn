# Fashion Search — Plan

## Architecture

```
Пользователь загружает фото/текст
        ↓
   CLIP модель (fine-tuned OpenCLIP ViT-L-14)
        ↓
   Embedding vector
        ↓
   Qdrant vector search → top-100 похожих
        ↓
   Фильтры (цвет, бренд, категория, цена)
        ↓
   Результаты пользователю
```

## Search Modes

Одна CLIP модель, разные режимы поиска через фильтры Qdrant:

| Режим | Описание | Qdrant запрос |
|-------|----------|---------------|
| Похожий стиль | Широкий поиск по визуальному сходству | `search(vector, limit=50)` |
| Та же модель | Тот же бренд, высокий threshold | `search(vector, filter={brand}, score > 0.85)` |
| Похожая вещь | Тот же цвет + категория | `search(vector, filter={color, category})` |

## Chatbot (шаблонный, без LLM)

Парсит intent пользователя и переводит в фильтры:

```
"хочу такие же но в чёрном"
  → intent: same_model + color:black
  → qdrant.search(vector, filter={brand: X, color: "black"})

"покажи похожие кроссовки"
  → intent: similar_item
  → qdrant.search(vector, filter={category: "shoes"})

"что ещё есть от этого бренда"
  → intent: same_brand
  → qdrant.search(vector, filter={brand: X})

"найди дешевле"
  → intent: similar + price_filter
  → qdrant.search(vector, filter={price < current_price})
```

Реализация: keyword matching + regex шаблоны, без API.

## Fine-tuning CLIP

### Data
- База: 295k легальных товаров (legal_items_clean.csv)
- Лейблинг: Streamlit UI (scripts/labeling_ui.py)
- Формат: triplets (anchor, positive, negative)

### Labeling Rules
- **Good**: та же модель другого цвета, или похожая вещь похожего цвета/стиля
- **Bad**: другой тип вещи, или похожая вещь но сильно другого цвета (если другой бренд)
- Форма/силуэт важнее цвета, но цвет тоже важен
- Точная модель перевешивает цвет

### Training Targets
- Minimum: 500-1000 positive (Good) пар
- Optimal: 2000-5000 positive пар
- Режимы: projection (быстро) → partial (last 2 blocks) → full

### Training Script
- `scripts/fine_tune_clip.py` — triplet loss, hard negative mining
- Modes: projection / partial / full

## Data Pipeline

1. `legal_items_clean.csv` — 362k товаров, очищено от мусора (gift cards, insurance, $0 items)
2. Images: `data/images/{source}/` (433k) + `data/images_cache/` (157k)
3. 295k товаров имеют скачанные картинки
4. Vectors → Qdrant для поиска

## Current Status (2026-03-22)

- [x] База легальных товаров (362k)
- [x] Картинки скачаны (295k с изображениями)
- [x] Labeling UI работает (scripts/labeling_ui.py)
- [x] Labeled: ~1700 пар (95 good / 1627 bad) — нужно больше Good
- [ ] Набрать 500+ Good пар
- [ ] Fine-tune CLIP (projection mode first)
- [ ] Rebuild vectors с fine-tuned моделью
- [ ] Chatbot с шаблонами
- [ ] UI с фильтрами по цвету/бренду/категории
