# 🏝️ Dynamic Island для Windows
<img width="1275" height="637" alt="image" src="https://github.com/user-attachments/assets/73656e93-3e39-46f6-bc7b-70c5b9414680" />

![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-blue) ![Python 3](https://img.shields.io/badge/Python-3-yellow) ![License MIT](https://img.shields.io/badge/License-MIT-green)

*A Dynamic Island overlay for Windows: media player, call alerts, timer, volume and charging indicators. Built with PyQt6.*

## Возможности
- Плеер: обложка, волна, прогресс, переключение треков
- Входящие звонки Discord / Telegram: **W** — принять, **L** — отклонить
- Таймер, индикатор громкости и зарядки
- Пружинная анимация, запуск вместе с Windows

## Установка
1. Установите [Python 3](https://www.python.org/downloads/) с галочкой **Add python.exe to PATH**.
2. Нажмите **Code → Download ZIP** и распакуйте в постоянную папку.
3. Запустите `install.bat`. Дальше для запуска — `run.bat`.

## Управление
| Действие | Результат |
|---|---|
| ЛКМ по острову | развернуть / свернуть |
| ПКМ | таймер, тест звонка, автозапуск, выход |

## Настройка
Размеры, отступы, таймеры и фразы звонков — в блоке `НАСТРОЙКИ` в начале `dynamic_island.py`.
Свои аватарки: `avatars/<имя контакта>.png`.

## Звонки: ограничения
Звонок виден, только если приложение прислало уведомление Windows. Проверка:

    .venv\Scripts\python dynamic_island.py --debug

Discord: принять Ctrl+Enter, отклонить Esc. В Telegram кнопки только открывают окно.

## Приватность
Приложение локально читает базу уведомлений Windows и никуда её не отправляет.
Картинки аватарок по ссылкам из уведомлений скачиваются.

## Удаление
Отключите автозапуск в меню, выйдите и удалите папку.

## Лицензия
[MIT](LICENSE)
