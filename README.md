# Heroes of Might and Magic V — Nintendo Switch (NRO)

![Heroes V Switch — banner](docs/banner.jpg)

**Русский** · English version below ↓

> **Важно:** сборка предназначена для **Heroes of Might and Magic V 1.6 от 1С
> (RU)**. Steam, GOG и другие ревизии/локализации **не поддерживаются**: NRO
> собран под конкретные `H5_Game.exe` и DLL. Для другой версии нужен отдельный
> NRO.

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
исходный Android-порт). Права на игру, её данные, исполняемые файлы и DLL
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

![How it fits together](docs/architecture.jpg)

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
- Отдельные пути `userdata/` (сейвы, профили, эмуляция CD) и `env.cfg`.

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

## Скриншоты

Снято на Nintendo Switch (портатив, 1280×768 → 720p). Системный оверлей в
левом верхнем углу закрыт плашкой проекта.

| | |
|---|---|
| ![](docs/screenshots/01-main-menu.jpg) | ![](docs/screenshots/02-adventure.jpg) |
| ![](docs/screenshots/03-hero.jpg) | ![](docs/screenshots/04-inferno.jpg) |
| ![](docs/screenshots/05-underground.jpg) | |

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

### Установка через NSP-форвардер

В релизе есть `heroes5-forwarder.nsp` — маленький ярлык, который запускает
`sdmc:/switch/heroes5/heroes5.nro` из главного меню.

1. Скопируйте NRO и файлы игры на карту как обычно.
2. Установите `heroes5-forwarder.nsp` через Goldleaf/Tinfoil/Awoo.
3. Запускайте «Heroes V Switch» из главного меню.

Нужны сигнатуры/`sigpatches` для Atmosphere. Форвардер не содержит файлов
игры. **Предупреждение:** установка forwarder-NSP и выход в онлайн могут
привести к бану консоли; используйте на свой риск, лучше офлайн.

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

---

## English

**An unofficial, non-commercial homebrew port of Heroes of Might and Magic V
for Nintendo Switch.** The original x86 game code is statically recompiled to
ARM and runs natively on the console; rendering goes through OpenGL ES (Mesa),
input through the gamepad, touch screen and the system software keyboard.

> **Important:** this build targets **Heroes of Might and Magic V 1.6 by 1C
> (Russian)**. Steam, GOG and other revisions/localizations are **not
> supported**: the NRO is bound to specific `H5_Game.exe` and DLL files. A
> different revision needs a separate NRO.

This is a **source-available fan project**, not a game distribution. The port
code is **GPLv3**; the game and its assets belong to Ubisoft / Nival.

### No game assets

The repository and the release **do not contain**:

- `data.pak`, `sound.pak`, music, videos, maps or textures;
- `H5_Game.exe` or the DLLs from `lifted/`;
- saves or profiles.

You must own a legal copy of Heroes of Might and Magic V 1.6 (1C / GOG /
Steam) and provide your own `game/`, `lifted/` and `userdata/` files. The NRO
is a recompiled build, not a redistribution of the original assets.

### Based on

[`phys-winner/pc_decomp_homm5`](https://github.com/phys-winner/pc_decomp_homm5)
0.9.1-dev, commit `ccaddd9` (GPLv3): the x86→C recompiler, Win32 compatibility
host, Direct3D 9→OpenGL ES bridge, edition glue and analysis tools.

The Switch host layer (`switch/`) and the patches to the Android host
(`patches/`) are this project's work.

### What changed

- **Switch host:** libnx applet loop, `NWindow`, EGL/GLES2, `padUpdate`, touch
  screen, `audout`, SD card, NRO packaging with devkitA64.
- **Rendering:** dedicated present thread, FSR1 upscale — 1280×768 in handheld
  (720p output), 1280×768→1080p in docked mode.
- **Input:** gamepad (`A`, `R`, sticks, `ZL/ZR`, `L`, `Minus`, `B/Plus`, `X`,
  `Y`), touch v2 (tap, double tap, long press, two-finger camera, pinch zoom).
  The touch model is inspired by the Heroes III Switch port (VCMI) and adapted
  to the HoMM5 UI.
- **On-screen keyboard:** press **L3** (left stick click) on a text field to
  open the system `swkbd`; the text is delivered to the game's edit control
  through the existing text queue. Nothing is prefilled.
- **LAN:** fixed the `sockaddr_in` layout difference between the Windows guest
  and libnx/newlib BSD (`sin_family` at offset 0 vs `sin_len` at offset 0).
  Without it, `bind`/`connect`/`sendto` rejected a valid `0.0.0.0:8889` and the
  LAN screen hung. Added directed broadcast, subnet sweep, peer echo and
  optional VPN peers. Ports: UDP **8888** (game), UDP **8889** (LAN matchmaker).
- **Timers:** real `SetTimer`/`KillTimer` with `WM_TIMER` posted to the owning
  guest thread's queue.
- **Stability/performance:** watchdog, short log (`VOID_LOG=1`), PGO/LTO,
  native heap/ring fast paths.

LAN was tested on two consoles on the same local network.

### Screenshots

Captured on Nintendo Switch (handheld, 1280×768 → 720p). The system overlay in
the top-left corner is covered by the project badge.

| | |
|---|---|
| ![](docs/screenshots/01-main-menu.jpg) | ![](docs/screenshots/02-adventure.jpg) |
| ![](docs/screenshots/03-hero.jpg) | ![](docs/screenshots/04-inferno.jpg) |
| ![](docs/screenshots/05-underground.jpg) | |

### Install

1. Copy from the release:

   ```text
   sdmc:/switch/heroes5/heroes5.nro
   sdmc:/switch/heroes5/env.cfg
   ```

2. Add your own game files:

   ```text
   sdmc:/switch/heroes5/game/      Bin, Data, DataLS, music, Video,
                                   hwcursors, profiles, splash.bmp
   sdmc:/switch/heroes5/lifted/    H5_Game.exe, fmod.dll, granny2.dll,
                                   libcurl.dll, msvcp71.dll, msvcr71.dll,
                                   UbiStats.dll, zlib1.dll, zlibwapi.dll
   sdmc:/switch/heroes5/userdata/  drive_c/setup.inx, profiles, saves
   ```

3. Launch from hbmenu: `hbmenu -> Heroes V`. The first start is slow: the game
   reads `data.pak` (>1 GB), so a black screen or splash can stay for tens of
   seconds.

### NSP forwarder

The release includes `heroes5-forwarder.nsp`, a tiny home-menu shortcut that
launches `sdmc:/switch/heroes5/heroes5.nro`.

1. Keep the NRO and game files on the SD card as usual.
2. Install `heroes5-forwarder.nsp` with Goldleaf/Tinfoil/Awoo.
3. Launch “Heroes V Switch” from the home menu.

Requires Atmosphere signature patches (`sigpatches`). The forwarder contains no
game files. **Warning:** installing forwarder NSPs and going online can lead to
a console ban; use at your own risk, preferably offline.

### Controls

```text
A ................ left click
R (short) ........ right click
R + right stick .. camera
Left stick ....... cursor / camera movement
ZL / ZR .......... zoom out / in
L ................ Shift (split an army stack)
L3 ............... on-screen keyboard for a text field
Minus ............ quicksave (F5) / skip a movie
B or Plus ........ Escape
X ................ Enter
Y ................ inventory
```

Touch: tap = click, second tap = move, double tap = open, long press = info,
two fingers = camera; drag/pinch for scroll/zoom.

### LAN

1. Both consoles on the same router (not a guest Wi-Fi, AP isolation off).
2. Host: `Multiplayer -> LAN -> Create game`.
3. Join: `Multiplayer -> LAN -> select the game -> connect`.
4. Both must use the same build.

If the second console does not see the game: check the subnet, AP isolation,
UDP broadcast on the router, and restart both games. The in-game “Internet”
button is the old Ubi.com service, which is dead — use LAN.

### Build from source

Prerequisites: devkitPro (devkitA64, libnx, switch-dev), CMake, Ninja,
Python 3, and your legally owned HoMM5 1.6 input files (see the upstream
readme). The build generates ~1370 C files and needs several GB of disk.

```bash
git clone https://github.com/phys-winner/pc_decomp_homm5.git upstream/pc_decomp_homm5
git -C upstream/pc_decomp_homm5 checkout ccaddd9
git -C upstream/pc_decomp_homm5 apply ../patches/0001-android-host-switch.patch

python switch/generate.py
cmake -S switch -B build/switch -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE=switch/switch-toolchain.cmake \
  -DCMAKE_BUILD_TYPE=Release -DH5_GUEST_PROFILE=OFF
ninja -C build/switch heroes5_game
python switch/link_ascii.py
```

The result is `build/switch/heroes5_game.nro`; copy it as
`switch/heroes5/heroes5.nro`. Generated code produced from the original
executables is local and must not be published.

### License and credits

- Port code and patches: **GNU GPL v3** (see `LICENSE`), matching the upstream
  Android port.
- Heroes of Might and Magic V, its data, executables and DLLs: Ubisoft / Nival.
  They are not included.
- Non-commercial project; not affiliated with Ubisoft or Nival.

Credits: `phys-winner/pc_decomp_homm5`, devkitPro/devkitA64/libnx, Mesa
(nouveau/NV120), MojoShader, zlib, AMD FSR1, VCMI / Heroes III Switch (touch
model), Nival / Ubisoft (original game).
