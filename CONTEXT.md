# CONTEXT — fashion-search

## 1) Цель проекта
Сделать production-ready поиск одежды по фото:
- пользователь загружает фото вещи;
- система находит максимально похожие вещи по базе;
- упор на форму/крой (не только цвет);
- без обучения собственной модели с нуля на первом этапе (MVP+ на готовых моделях).

---

## 2) Текущий стек и окружение
- Репозиторий: `/home/fashion-search`
- Backend: FastAPI (локальные скрипты + API)
- Frontend: Next.js (`web/`)
- Данные: SQLite (`data/catalog.db`)
- Векторный пайплайн: Grounding DINO + SAM2 + CLIP + FAISS
- Сервер: Ubuntu (`65.21.226.228`)
- Работа через VS Code Remote SSH

---

## 3) Что уже сделано
- Добавлен pre-vector pipeline нормализации категорий:
  - `scripts/normalize_catalog.py`
  - доп. скрипт для LLM-донормализации unknown: `scripts/resolve_unknown_with_llm.py`
- Сформирован `data/items_for_vectors.csv` (включает все фото из `product_images`, fallback на `products.image_url`)
- В Colab подготовлен ноутбук:
  - `scripts/colab_dino_sam2_clip_vectors.ipynb`
- На сервере подняты Farfetch detail-парсеры (`forward` + `reverse`) и сбор в `product_images`.

---

## 4) Важные текущие процессы
### Farfetch parser
Скрипт:
- `scripts/farfetch_detail_pass.py`

Запуск:
- `--forward --resume`
- `--reverse --resume`

Логи:
- `data/logs/farfetch_detail_forward.log`
- `data/logs/farfetch_detail_reverse.log`
- `data/logs/*err.log`

Прогресс:
- `data/farfetch_detail_progress.json`
- Фото пишутся в таблицу `product_images`.

---

## 5) Telegram уведомления
Скрипт:
- `scripts/tg_notify_parser.py`

Фоновый запуск (каждые 30 сек):
- loop через `nohup bash -c 'while true; ...; sleep 30; done'`

Лог loop:
- `data/logs/tg_notify_loop.log`

Важно:
- токены/секреты не хранить в git и не вставлять в чат.

---

## 6) Что осталось сделать (приоритет)
1. Стабилизировать парсинг Farfetch (минимум `imgs=0`, retries, anti-block стратегия).
2. Завершить сбор каталога (цель: максимум товаров с фото).
3. Прогнать DINO+SAM2+CLIP на `items_for_vectors.csv`.
4. Построить FAISS IVF-PQ индекс для >100k.
5. Подключить индекс в backend (category-aware search).
6. Добавить rerank (visual + category + color).
7. Финальная интеграция в UI + chat flow.

---

## 7) Критичные файлы
- `data/catalog.db`
- `data/farfetch_detail_progress.json`
- `scripts/farfetch_detail_pass.py`
- `scripts/tg_notify_parser.py`
- `scripts/normalize_catalog.py`
- `scripts/resolve_unknown_with_llm.py`
- `data/items_for_vectors.csv`

---

## 8) Быстрые команды
### Проверка прогресса фото:
```bash
python - << 'PY'
import sqlite3
con=sqlite3.connect('data/catalog.db')
cur=con.cursor()
print("images:", cur.execute("select count(*) from product_images where product_id like 'farfetch_%'").fetchone()[0])
print("products_with_images:", cur.execute("select count(distinct product_id) from product_images where product_id like 'farfetch_%'").fetchone()[0])
con.close()
PY
