# Fashion Search — Plan to Ideal Quality

## 1. Data Quality (foundation — without this rest is useless)

- [x] Legal items database (362k products)
- [x] Clean junk (insurance, gift cards, test items)
- [ ] Fill missing colors — extract from product name or image (e.g. "Black Bomber" -> color: black)
- [ ] Normalize categories — много "clothing", "men_apparel" без конкретики. Обогатить через LLM или rules
- [ ] Deduplicate — одинаковые товары с разных источников (farfetch + ssense = один и тот же item)

## 2. Image Quality (CLIP видит только картинку)

- [ ] Background removal (rembg/SAM2) — убрать фон, оставить только вещь
- [ ] Segmentation — если на фото look целиком, вырезать отдельные вещи (куртка отдельно, штаны отдельно)
- [ ] Выкинуть плохие картинки — placeholder/stock images, низкое разрешение, фото бирки вместо вещи

## 3. CLIP Fine-Tune (учим модель различать детали)

- [x] Labeling UI создан
- [x] 583 Good / 4066 Bad pairs
- [ ] Довести до 2000+ Good pairs с покрытием всех категорий
- [ ] Первый fine-tune (projection mode) — быстрый тест
- [ ] Evaluation: сравнить base CLIP vs fine-tuned на тестовых запросах
- [ ] Если прирост < 10% — partial mode (unfreeze last 2 blocks)
- [ ] Итеративно: label -> train -> evaluate -> label more

## 4. Vector Search (Qdrant)

- [ ] Rebuild vectors с fine-tuned моделью
- [ ] Настроить Qdrant: HNSW parameters (ef, m) для баланса speed/quality
- [ ] Payload filters: brand, category_norm, color, price range, gender
- [ ] Reranking: top-100 по vector -> rerank по metadata match

## 5. Search Modes (UI/chatbot)

- [ ] "Similar style" — чистый vector search, без фильтров
- [ ] "Same model" — vector + filter(brand=X) + high threshold
- [ ] "Same color/cut" — vector + filter(color=X, category=X)
- [ ] Template chatbot — парсит intent -> фильтры Qdrant:
  - "хочу такие же но в черном" -> color filter
  - "покажи похожие кроссовки" -> category filter
  - "что есть от этого бренда" -> brand filter

## 6. Feedback Loop (continuous improvement)

- [ ] Logging search results + user clicks (какие результаты выбирают)
- [ ] Click data -> автоматические Good/Bad pairs для дообучения
- [ ] A/B testing: base CLIP vs fine-tuned, measure CTR

---

## Priority Order

1. **Labeling to 2000 Good** — biggest bang for buck
2. **First fine-tune + eval** — see actual improvement
3. **Background removal on all images** — huge quality boost
4. **Rebuild vectors** — deploy fine-tuned model
5. **Filters in Qdrant** — search modes
6. **Chatbot** — UX layer
7. **Feedback loop** — long-term improvement
