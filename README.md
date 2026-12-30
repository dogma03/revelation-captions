# Revelation · Субтитры

Локальные субтитры и перевод потока приложения. Модели отдельно. Зависимости — `services`.

Для отдельных функций в Arch Linux используются пакеты `pipewire-audio uv`.

## Установка без Control

Для начала нужны Git и Python 3.12 или новее. Запусти из клона этого репозитория в сеансе Wayland с Quickshell.

```bash
./install.sh --plan
./install.sh
~/.local/bin/revelation start
```

Для установки без сети положи рядом `revelation-core` и `revelation-services` и выполни `./install.sh --offline`. При отдельном клоне с GitHub установщик получает недостающие зависимости по хешам из `install.sh` у владельца `origin`. Для другого источника задай `REVELATION_SOURCE` с путём к папке репозиториев или адресом вида `https://github.com/dogma03`.

Обычная установка выполняется от пользователя. На Arch Linux `./install.sh --deps` дополнительно предложит установить пакеты через sudo и pacman, включая Rust с Cargo. Для локальных модулей используется последний коммит. Повторный запуск обновляет модуль и его зависимости, сохраняя другие выбранные компоненты. Для переноса старого цельного профиля сначала проверь `./install.sh --migrate --plan`. Вариант `--migrate` заменит его этим набором. Для возврата выполни `~/.local/bin/revelation rollback` и снова `~/.local/bin/revelation start`.

## Настройки

Открой [пример captions.toml](profile/defaults/captions.toml) или редактируй свою копию. Изменения подхватываются после сохранения. При ошибке сохраняются рабочие значения.

```bash
~/.local/bin/revelation config edit captions
~/.local/bin/revelation config check captions
```

Общие параметры находятся в `common.toml`. Команда `revelation config show captions` выводит действующие значения, `revelation config apply captions` повторно применяет все указанные поля. Обновление сохраняет файлы пользователя. Удаление через `revelation remove captions` доступно, пока модуль не нужен другим компонентам.

## Настройка

Модели скачиваются отдельно, распознавание идёт локально. Воспроизведи звук в приложении и получи список потоков.

```bash
profile="${XDG_CONFIG_HOME:-$HOME/.config}/quickshell/kiroshi"
python3 -IB "$profile/caption-setup.py"
python3 -IB "$profile/captions.py" probe
```

Для потока из `streams` подставь значение `key` вместо `KEY`. Первая команда запускает перевод на русский, вторая останавливает захват.

```bash
qs -c kiroshi ipc call kiroshiTools captions start:KEY:auto:ru
qs -c kiroshi ipc call kiroshiTools captions stop
```

Графический выбор потока доступен в Control в разделе «Субтитры». Обновление модулей сохраняет загруженные модели.

Тесты используют подмену распознавателя и потоков. Для проверки обработки PCM нужен NumPy.

```bash
python3 -IB -m unittest discover -s tests
```

## Устройство модуля

В `module.json` хранится контракт версии 1. Точка входа — `CaptionsModule.qml`. Содержимое `profile/` попадает в общий профиль Quickshell только после выбора модуля. Для общего выпуска обнови каталог и установщики командой `tools/repos.py commit` в репозитории Control.

Исходная версия выделена из [dogma03/Revelation-shell](https://github.com/dogma03/Revelation-shell) на коммите `de6e0cf`. Там сохранена история до разделения.
