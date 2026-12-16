# StreamedJams

<img src="static/streamedjams.png" alt="Логотип StreamedJams" width="64" height="64">

Локальный веб-инструмент для скачивания медиа, конвертации файлов и работы с PDF. Обработка выполняется на вашем компьютере. Интерфейс в стиле Windows 95 работает в браузере.

- **Downloader** сохраняет доступные видео, аудио, изображения и подборки. При необходимости сразу обрезает или конвертирует файл.
- **Converter** обрабатывает файлы с диска, пересобирает совместимые дорожки без перекодирования и экспортирует стикеры Telegram.
- **PDF** объединяет, разделяет, упорядочивает и экспортирует документы с миниатюрами исходных страниц.

## Установка

Нужен **Python 3.10+**. Для видео и аудио установите **FFmpeg 5.1+** с FFprobe и кодировщиками H.264, VP9, MP3 и Opus. Для YouTube нужен **Deno 2.3+**. Пакет `yt-dlp[default]` устанавливает yt-dlp-ejs. PDF-инструменты работают без FFmpeg и Deno. [FFmpeg](https://ffmpeg.org/download.html) · [Deno](https://docs.deno.com/runtime/getting_started/installation/) · [Требования yt-dlp для YouTube](https://github.com/yt-dlp/yt-dlp/wiki/EJS)

### Windows

```powershell
.\Install-StreamedJams.cmd
.\Start-StreamedJams.cmd
```

Установщик проверяет Python и пакеты, пробует кодирование MP3 и VP9 и проверяет запуск FFprobe и Deno. Для отсутствующих FFmpeg и Deno он использует WinGet. `--check` запускает проверку без установки. `--with-browser` добавляет Chromium для Playwright и проверяет запуск браузера. Если WinGet изменил PATH, откройте новый терминал.

### macOS и Linux

Установите FFmpeg и Deno через менеджер пакетов, затем запустите приложение.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

Откройте [http://127.0.0.1:8765](http://127.0.0.1:8765). Сервис слушает только loopback. Аргумент `--port 8766` позволяет выбрать другой порт. Для остановки нажмите **Ctrl+C**.

## Загрузка

1. Вставьте ссылку или введите название и нажмите **Check link** либо **Search**.
2. Выберите тип медиа и исходное качество. **≈** рядом с размером или битрейтом означает оценку.
3. Включите **Convert after download**, если нужен другой формат или целевой размер. Для видео можно заранее отметить **Trim before saving** и выбрать начало и конец. StreamedJams скачает исходные дорожки, вырежет фрагмент локально и отдаст только результат.

| Источник | Что поддерживается |
|---|---|
| YouTube | Публичные отдельные видео и поиск по названию с приоритетом YouTube Music. |
| VK Видео и ВКонтакте | Отдельные видео, публичные плейлисты VK Видео и открытые фотоальбомы. Ссылки `live-` и `clip-` нормализуются перед обработкой. |
| Rutube | Публичные отдельные видео. |
| Vimeo | Официальные ссылки скачивания, открытые владельцем. При необходимости укажите `STREAMEDJAMS_VIMEO_TOKEN` для Vimeo API. |
| Instagram и TikTok | Изображения из открытых публикаций и каруселей. Для видео используется доступный вариант сохранения, который предоставляет площадка. |
| Flickr | Открытые альбомы с разрешённым скачиванием фотографий в ZIP. |
| Wikimedia Commons | Открытые категории с поддерживаемыми лицензиями в ZIP. В архив входит `credits.json` с авторами, лицензиями и ссылками. |
| Яндекс Музыка | Поиск треков, публичные альбомы и плейлисты, подбор отдельно опубликованных записей и сборка ZIP. |
| Spotify | Публичные карточки треков и поиск отдельно опубликованных аудиофайлов. Для поиска по названию внутри Spotify настройте Web API. |
| Другие источники | Прямые HTTP(S)-ссылки на медиа и совместимые экстракторы yt-dlp. |

Доступность загрузки зависит от записи и разрешений источника. DRM, закрытые публикации и незавершённые эфиры не поддерживаются. Для Wikimedia Commons и Flickr обработчик соблюдает `Retry-After` при HTTP 429. При наличии `aria2c` подходящие прямые файлы могут скачиваться параллельно. [Поддерживаемые сайты yt-dlp](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md)

### Spotify и Яндекс Музыка

**Find licensed copies** ищет отдельно опубликованные записи через Incompetech, Wikimedia Commons, Internet Archive и ccMixter. В результатах указываются источник, лицензия, версия, битрейт и длительность. Для недоступных треков Яндекс Музыки **Find on YouTube Music** ищет совпадения на YouTube. Карточка совпавшей версии позволяет перейти к лицензированным публикациям исходной записи.

Для поиска по каталогу Spotify задайте в окружении `STREAMEDJAMS_SPOTIFY_CLIENT_ID` и `STREAMEDJAMS_SPOTIFY_CLIENT_SECRET`. Данные берутся из созданного приложения в Spotify Developer Dashboard. Для Development Mode Spotify может требовать Premium у владельца приложения. По готовым ссылкам на треки доступна публичная карточка. Переменные с прежним префиксом `MEDIAFORMA_` читаются как резервные. [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) · [Условия Development Mode](https://developer.spotify.com/blog/2026-02-06-update-on-developer-access-and-platform-security)

### Расширение для Chromium

На странице `chrome://extensions` или `edge://extensions` включите режим разработчика и загрузите распакованную папку `browser-extension`. Расширение передаёт выбранную ссылку в локальный загрузчик на порту 8765.

## Конвертация

**Choose on disk** передаёт приложению локальный путь и позволяет работать с файлами больше 2 ГиБ. Для таких исходников место сохранения выбирается перед обработкой. Загрузка через браузер и перетаскивание ограничены 2 ГиБ. На Windows по желанию можно открыть окно FFmpeg на время конвертации.

В **Custom settings** задайте формат, качество, разрешение или целевой размер. Для обычного видео **Trim video** открывает таймлайн и поля начала и конца. Точная обрезка выполняется при перекодировании. Целевой размер для фрагмента рассчитывается по его длительности.

| Пресеты | Что сохраняется |
|---|---|
| WebM → MP4, MOV / MKV → MP4, видео → MKV, MKV / MP4 → WebM | Совместимые видео- и аудиодорожки копируются без перекодирования. Возможность копирования зависит от кодеков. |
| WAV ↔ FLAC | PCM-аудио поддерживаемой разрядности. Исходные частота дискретизации и каналы сохраняются. |
| AAC ↔ M4A | AAC копируется без перекодирования. |
| PNG → WebP, WebP → PNG, JPEG / BMP → PNG | Сохраняются декодированные пиксели. Анимированный WebP сохраняется в APNG. |
| Telegram video sticker | Фрагмент до 3 секунд в WebM с VP9. Размер показывается до сохранения, доступны варианты уменьшения. |
| Telegram static sticker | PNG с прозрачным полем 512 × 512. |

Несовместимые пресеты помечены в меню как **unavailable**. Для точной обрезки используйте **Custom settings**. [Копирование дорожек и позиционирование в FFmpeg](https://ffmpeg.org/ffmpeg.html#Streamcopy) · [Форматы изображений Pillow](https://pillow.readthedocs.io/en/stable/handbook/image-file-formats.html) · [Видео-стикеры Telegram](https://core.telegram.org/stickers/webm-vp9-encoding)

## PDF

Выберите инструмент и добавьте документы. Миниатюры показывают все доступные страницы в порядке файлов. Для **Images to PDF** отображаются исходные изображения. В **Unlock PDF** страницы защищённого документа можно посмотреть после ввода действующего пароля через **Preview with password**.

- **Organize pages** позволяет перетаскивать, поворачивать, дублировать и удалять страницы.
- Остальные инструменты объединяют, разделяют, поворачивают, сжимают и экспортируют PDF, добавляют номера страниц и водяные знаки, ставят и снимают пароль.
- За одну операцию можно загрузить до 20 файлов, 250 страниц и 256 МиБ исходных данных. При обработке PDF с электронной подписью действительность подписи не сохраняется.

Для кириллицы в водяных знаках и нумерации можно указать системный шрифт TrueType через `STREAMEDJAMS_PDF_FONT`.

## Звуки и временные файлы

Звуки интерфейса включаются кнопкой **Sound off**. Чтобы использовать WAV из собственной установки Windows 95, укажите папку в `STREAMEDJAMS_WIN95_MEDIA` или положите их в локальную папку `windows95-media`. Поддерживаются `The Microsoft Sound.wav`, `chimes.wav`, `ding.wav`, `tada.wav` и `chord.wav`.

Временные файлы обрабатываются в рабочей папке сеанса. Завершённые задачи удаляются через два часа без обращения. Результаты, которые нужны после остановки сервиса, сохраните заранее.

## Проверка

Запустите тесты через Python из виртуального окружения.

```sh
python -m unittest discover -s tests -v
```

Для ручной проверки можно использовать [видеотрейлер Big Buck Bunny](https://media.w3.org/2010/05/bunny/trailer.mp4) и [авторскую публикацию Monkeys Spinning Monkeys](https://incompetech.com/music/royalty-free/index.html?isrc=USUAN1400011).

## Благодарности и источники

- [yt-dlp](https://github.com/yt-dlp/yt-dlp), [yt-dlp-ejs](https://github.com/yt-dlp/ejs), [Deno](https://deno.com/), [aria2](https://aria2.github.io/) и [Requests](https://requests.readthedocs.io/) для извлечения форматов и передачи медиа.
- [FFmpeg и FFprobe](https://ffmpeg.org/), [Pillow](https://python-pillow.org/), [Mutagen](https://mutagen.readthedocs.io/), [MediaInfo](https://mediaarea.net/MediaInfo), [ExifTool](https://exiftool.org/), [libvips](https://www.libvips.org/) и [Chromaprint](https://acoustid.org/chromaprint) для обработки медиа, миниатюр и метаданных.
- [Flask](https://flask.palletsprojects.com/), [Waitress](https://docs.pylonsproject.org/projects/waitress/) и [Playwright](https://playwright.dev/) для локального интерфейса и проверки в браузере.
- [pypdf](https://pypdf.readthedocs.io/), [PDFium](https://pdfium.googlesource.com/pdfium/), [pypdfium2](https://pypdfium2.readthedocs.io/) и [ReportLab](https://www.reportlab.com/) для PDF.
- [Instaloader](https://instaloader.github.io/), [gallery-dl](https://gdl-org.github.io/), [TikTokApi](https://github.com/davidteather/TikTok-Api), [ytmusicapi](https://ytmusicapi.readthedocs.io/) и [Spotipy](https://spotipy.readthedocs.io/) за инструменты и справочные реализации для источников.
- [Wikimedia Commons](https://commons.wikimedia.org/), [Openverse](https://openverse.org/), [Internet Archive](https://archive.org/), [ccMixter](https://ccmixter.org/), [Incompetech](https://incompetech.com/) и авторам, которые публикуют медиа с открытыми лицензиями.
- [Limehawk 95](https://95.limehawk.io/) за визуальный референс в стиле Windows 95 и [iLovePDF](https://www.ilovepdf.com/) за референс подбора PDF-инструментов.
