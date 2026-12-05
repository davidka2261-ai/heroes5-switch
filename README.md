# Heroes of Might and Magic V — Nintendo Switch (NRO)

Неофициальный homebrew-порт Heroes of Might and Magic V для Nintendo Switch
(Atmosphere/hbmenu). Игровой x86-код рекомпилируется в ARM и исполняется на
приставке; рендер идёт через OpenGL ES (Mesa), ввод — геймпад, сенсор и
экранная клавиатура.

**English:** an unofficial homebrew port of Heroes of Might and Magic V for
Nintendo Switch, built on top of the Android port
[`phys-winner/pc_decomp_homm5`](https://github.com/phys-winner/pc_decomp_homm5)
(GPLv3). No game assets are distributed: you must own the game and provide your
own `game/` and `lifted/` files.

---

## Важно: файлов игры здесь нет

В репозитории и в релизе **нет** файлов оригинальной игры:

- нет `data.pak`, `sound.pak`, музыки, видео, карт и текстур;
- нет `H5_Game.exe` и DLL из `lifted/`;
- нет сохранений и профилей.

NRO — это результат рекомпиляции. Чтобы игра запустилась, нужна **ваша
собственная легальная копия** Heroes of Might and Magic V 1.6 (1С / GOG /
Steam). Вы добавляете её файлы в `switch/heroes5/` по инструкции ниже.

Проект **некоммерческий**. Код порта распространяется по **GPLv3** (как и
исходный Android-порт). Права на игру, её данные, executables и DLL
принадлежат Ubisoft/Nival. Не выкладывайте файлы игры в публичный доступ.

---

## Что взято за основу

Основа — Android-порт
[`phys-winner/pc_decomp_homm5`](https://github.com/phys-winner/pc_decomp_homm5),
версия **0.9.1-dev**, коммит `ccaddd9`. Оттуда взяты:

- статическая рекомпиляция x86 → C и runtime `pcrecomp`;
- Win32-совместимый хост (файлы, реестр, окна, сообщения, звук);
- мост Direct3D 9 → OpenGL ES и MojoShader;
- генератор edition-glue и работа с тремя движками (vanilla 1.6, HoF 2.1,
  ToE 3.1);
- PGO/LTO-профили и инструменты анализа.

Switch-слой (`switch/`) и правки Android-хоста (`patches/`) — наша работа.
Они не входят в upstream и лежат здесь отдельно.

---

## Что изменено и добавлено

### Платформа Switch

- Точка входа и цикл приложения на **libnx**: `NWindow`, EGL/GLES2, `padUpdate`,
  touch screen, `audout`, файловая система SD.
- Сборка **NRO** через devkitA64 + `switch-toolchain.cmake`; отдельный
  `link_ascii.py` для не-ASCII путей на Windows.
- Отдельный поток отправки кадров (`H5_RENDER_THREAD=1`), FSR1-апскейл:
  портатив 1280×768 → 720p, док 1280×768 → 1080p.
- Watchdog: при остановке Present пишет в лог текущую гостевую функцию,
  последние входы и список гостевых потоков.
- Аккуратные пути `userdata/` (сейвы, профили, эмуляция CD), `env.cfg`.

### Ввод

- Геймпад: `A` — левый клик, `R` — правый клик, правый стик — курсор,
  `ZL/ZR` — зум, `L` — Shift (разделение стека), `X` — Enter, `Y` —
  инвентарь, `B/Plus` — Escape, `Minus` — быстрый сейв/пропуск ролика.
- Сенсорный режим v2: тап — клик, повторный тап — движение, двойной — открыть,
  долгий — информация, два пальца — камера; прокрутка и pinch-zoom. Модель
  вдохновлена сенсорным управлением Heroes III Switch (VCMI) и адаптирована
  под интерфейс HoMM5.
- **Экранная клавиатура (L3):** нажатие левого стика открывает системную
  `swkbd` для поля ввода (имя в LAN, имя сохранения и т.п.). Текст передаётся
  в игру через существующий текстовый движок; предзаполнения нет.
- `SetTimer`/`KillTimer`: настоящие таймеры Windows с `WM_TIMER` в очередь
  нужного гостевого потока (нужно циклам fade/ожидания).

### LAN

- Исправлена раскладка `sockaddr_in`: Windows-гость (`sin_family` в offset 0)
  и libnx/newlib BSD (`sin_len` в offset 0) конвертируются по полям, а не
  `memcpy`. Без этого `bind`/`connect`/`sendto` отвергали корректный
  `0.0.0.0:8889`, и LAN-экран зависал.
- UDP **8888** (игра) и **8889** (LAN matchmaker); 5-байтный broadcast-пинг,
  ответы хоста, обнаружение сессий.
- Directed broadcast по каждому LAN-интерфейсу, периодический sweep подсети и
  эхо последним отправителям — обход Wi-Fi AP isolation и потери broadcast.
- Опциональные VPN-пиры (`port_lan_vpn`) для Tailscale/подобных сетей.
- LAN проверен на двух приставках в одной локальной сети.

### Производительность и стабильность

- Нативные fast-path для heap и ring-буфера, PGO + LTO для горячего кода.
- Отдельный render-поток, FSR1, аккуратная синхронизация кадров.
- Короткий лог (`VOID_LOG=1`) без `VOID_VERBOSE`: ключевые события, сеть,
  watchdog; подробный лог включается только для диагностики.
- Сборка через `generate.py` → CMake/Ninja → `link_ascii.py`; NRO не требует
  установки как обычное приложение.

---

## Установка (без сборки)

1. Возьмите NRO из **Releases** и положите на карту:

   ```text
   sdmc:/switch/heroes5/heroes5.nro
   sdmc:/switch/heroes5/env.cfg
   ```

2. Добавьте **свои** файлы игры (их нет в релизе):

   ```text
   sdmc:/switch/heroes5/game/      Bin, Data, DataLS, music, Video,
                                   hwcursors, profiles, splash.bmp
   sdmc:/switch/heroes5/lifted/    H5_Game.exe, fmod.dll, granny2.dll,
                                   libcurl.dll, msvcp71.dll, msvcr71.dll,
                                   UbiStats.dll, zlib1.dll, zlibwapi.dll
   sdmc:/switch/heroes5/userdata/  drive_c/setup.inx, профили, сейвы
   ```

   Файлы `game/` и `lifted/` берутся из вашей легальной установки игры
   (1С/GOG/Steam). `userdata/drive_c/setup.inx` нужен, чтобы игра видела
   установочный диск; если у вас уже есть рабочий `switch_kit`, скопируйте
   `userdata` оттуда.

3. Запускайте из hbmenu: `hbmenu -> Heroes V`. Первый запуск долгий
   (чтение `data.pak` > 1 ГБ) — чёрный экран/заставка могут висеть десятки
   секунд, это нормально.

### Управление (кратко)

```text
A ................ левый клик
R (коротко) ...... правый клик
R + правый стик .. камера
Левый стик ....... курсор/движение камеры
ZL / ZR .......... зум
L ................ Shift (разделение стека)
L3 ............... экранная клавиатура для поля ввода
Minus ............ быстрый сейв (F5) / пропуск ролика
B или Plus ....... Escape
X ................ Enter
Y ................ инвентарь
```

Сенсор: тап/двойной/долгий/два пальца — см. полный README в комплекте.

### LAN

1. Обе приставки — в одной сети (не гостевой Wi-Fi), AP isolation выключен.
2. Один игрок: `Мультиплеер -> LAN -> Создать игру`.
3. Второй: `Мультиплеер -> LAN -> выбрать игру -> подключиться`.
4. Версии комплекта должны совпадать.

Если вторая приставка не видит игру: проверьте одну подсеть, AP isolation,
UDP broadcast на роутере, перезапустите игру на обеих консолях.

---

## Сборка из исходников

Нужны:

- devkitPro с devkitA64, libnx, switch-dev;
- CMake + Ninja;
- Python 3;
- ваша легальная установка HoMM5 1.6 (входные exe/DLL) — по инструкции
  upstream `pc_decomp_homm5/readme.md`;
- Windows/Linux с достаточным местом (сборка генерирует ~1370 C-файлов).

Шаги:

```bash
git clone https://github.com/phys-winner/pc_decomp_homm5.git upstream/pc_decomp_homm5
git -C upstream/pc_decomp_homm5 checkout ccaddd9
git -C upstream/pc_decomp_homm5 apply ../patches/0001-android-host-switch.patch

# switch/ уже лежит в корне этого репозитория
python switch/generate.py
cmake -S switch -B build/switch -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE=switch/switch-toolchain.cmake \
  -DCMAKE_BUILD_TYPE=Release -DH5_GUEST_PROFILE=OFF
ninja -C build/switch heroes5_game
python switch/link_ascii.py     # нужен на Windows с не-ASCII путём
```

Готовый NRO: `build/switch/heroes5_game.nro`. Скопируйте его как
`switch/heroes5/heroes5.nro` и добавьте свои `game/`, `lifted/`, `userdata/`.

`switch/generate.py` читает входные файлы из дерева upstream; файлы игры
генерируются локально и **не** коммитятся. Не публикуйте сгенерированный
код, полученный из оригинальных исполняемых файлов.

---

## Лицензия и правовой статус

- Код порта и наши правки: **GNU GPL v3** (см. `LICENSE`), как upstream
  `pc_decomp_homm5`.
- Игра Heroes of Might and Magic V, её данные, `H5_Game.exe`, DLL, музыка,
  видео и карты — собственность Ubisoft/Nival. Они **не** входят в этот
  репозиторий и релиз.
- Проект некоммерческий. Авторы не связаны с Ubisoft/Nival.
- Если вы распространяете NRO или сборку, вы обязаны соблюдать GPLv3 для кода
  и не распространять файлы игры без законного права.

## Благодарности

- [`phys-winner/pc_decomp_homm5`](https://github.com/phys-winner/pc_decomp_homm5) —
  Android-порт, рекомпилятор, Win32-хост, D3D9→GLES, инструменты.
- devkitPro, devkitA64, libnx.
- Mesa (nouveau/NV120), MojoShader, zlib, AMD FSR1.
- VCMI / Heroes III Switch — модель сенсорного управления.
- Авторы HoMM5 — Nival/Ubisoft.

## Ссылки

- Релизы: `https://github.com/davidka2261-ai/heroes5-switch/releases`
- Исходный Android-порт: `https://github.com/phys-winner/pc_decomp_homm5`
