# switch/ — платформенный слой и NRO

Здесь будет жить Switch-версия хоста: инициализация, окно, EGL/GLES, ввод,
звук, файловая система и точка входа вместо `android_main.c`.

## Сейчас

В сборке три NRO:

| файл | исходник | что проверяет |
|------|----------|----------------|
| `heroes5.nro` | `src/main.c` | этап 0: тулчейн → NRO → консоль → SD → ввод |
| `heroes5_diag.nro` | `diag/diag.c` | память процесса, ASLR/heap/alias-регионы, `malloc` до 3.25 ГБ, `svcMapMemory`, `virtmemFindAslr` |
| `heroes5_gfx.nro` | `gfx/gfx.c` | EGL + GLES2 + nouveau: окно, контекст, шейдеры, `eglSwapBuffers` |

`src/main.c` создаёт `sdmc:/switch/heroes5/`, читает необязательный
`hello.txt`, пишет `hello.log`, показывает версию прошивки и выходит по `+`.

`diag` пишет `sdmc:/switch/heroes5/diag.log`. Его нужно прогнать **дважды**:
из альбома (applet-режим) и через title override (application-режим) —
в них разный лимит памяти. `gfx` пишет `gfx.log` и не открывает консоль,
потому что дисплеем владеет EGL.

## Сборка

```powershell
cd "E:\Проект Герои\switch"
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

Скрипт сам задаёт `DEVKITPRO=C:\devkitPro\msys2\opt\devkitpro`, использует
`switch-toolchain.cmake` (штатный `cmake/Switch.cmake` требует msys2-CMake)
и собирает все три NRO в `build\switch\`.

## Установка

```
SD:/switch/heroes5/heroes5.nro
SD:/switch/heroes5/heroes5_diag.nro
SD:/switch/heroes5/heroes5_gfx.nro
```

Запуск через hbmenu (Atmosphere). Логи пишутся на SD.

## Дальше

1. По `diag.log` выбрать backend гостевой памяти (фиксированная база через
   `svcMapMemory` либо runtime-база на heap) и реализовать `memory.c`.
2. Заменить `android_main.c` на libnx-цикл: `nwindowGetDefault`, EGL,
   `padUpdate`, `audout`.
3. Подключить сгенерированный код vanilla 1.6 и хост upstream; сначала без
   порт-патчей, до главного меню.

