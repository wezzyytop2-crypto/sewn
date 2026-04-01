# Контекст проекта fashion-search для Бэна

## Проект
Visual search для одежды. Пользователь загружает фото → находим похожие товары.

## Стек
- FastAPI + Qdrant + PostgreSQL
- CLIP ViT-L-14 (OpenAI), 768 dim embeddings
- rembg для сегментации
- Systemd: fashion-search.service
- Домен: search.sewn.network

## Текущая проблема
Domain gap: БД индексирована из raw images, query использует rembg сегментацию → mismatch

## Файлы
- /home/fashion-search/app/search.py — поиск, реранкинг
- /home/fashion-search/scripts/gpu_build_vectors.py — индексирование
- /home/fashion-search/scripts/labeling_ui.py — UI для разметки
- /home/fashion-search/scripts/fine_tune_clip.py — fine-tune pipeline
- /home/fashion-search/models/clip_finetuned/best_model.pt — fine-tuned модель (2.7GB)
- /home/fashion-search/data/clip_labels.csv — 1000 размеченных пар

## План улучшения
1. Fix domain gap (DINO+SAM2 или rembg переиндексирование)
2. Multimodal embeddings (image + text)
3. Реранкинг v2 (color/style)
4. Fine-tune CLIP на 6000 парах разметки

## Важно
- БД: 158k товаров в catalog.db (источники: adidas, nike, farfetch, zara и т.д.)
- Qdrant: 299.6k векторов
- Разметка: 1000 пар в data/clip_labels.csv (good: ~50, bad: ~950)
