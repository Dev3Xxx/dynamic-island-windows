# Dynamic Island для Windows 10/11
<img width="1275" height="637" alt="image" src="https://github.com/user-attachments/assets/4d420821-ae54-45ec-ba2f-4f49a1a7ef2f" />

«Остров» как на iPhone сверху экрана: плеер, звонки Discord/Telegram, таймер, громкость, зарядка.

## Установка
1. Установите [Python 3](https://www.python.org/downloads/) (галочка **Add python.exe to PATH**).
2. Скачайте проект (Code → Download ZIP) и распакуйте в постоянную папку.
3. Запустите `install.bat`. Дальше для запуска — `run.bat`.

## Управление
- ЛКМ — развернуть / свернуть.
- ПКМ — таймер, тест звонка, автозапуск, выход.

## Звонки
Ловятся только те, о которых приложение шлёт уведомление Windows. Включите уведомления для Discord/Telegram
(в Telegram — системные уведомления Windows). Проверка: `.venv\Scripts\python dynamic_island.py --debug`.
Discord: принять Ctrl+Enter, отклонить Esc. Telegram: кнопки только открывают окно.

Приложение локально читает базу уведомлений Windows и никуда её не отправляет
(картинки аватарок по ссылкам из уведомлений скачиваются).

Свои аватарки: `avatars/<имя контакта>.png`.

## Удаление
Отключите автозапуск в меню, выйдите и удалите папку.
