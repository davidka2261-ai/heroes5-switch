# switch/ — платформенный слой и NRO

Switch-версия хоста: инициализация libnx, `NWindow`, EGL/GLES2, ввод
(геймпад, сенсор, экранная клавиатура), звук, файловая система SD и точка
входа вместо `android_main.c`.

## Сборка

Полная инструкция — в [`../README.md`](../README.md). Кратко:

```bash
python switch/generate.py
cmake -S switch -B build/switch -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE=switch/switch-toolchain.cmake \
  -DCMAKE_BUILD_TYPE=Release -DH5_GUEST_PROFILE=OFF
ninja -C build/switch heroes5_game
python switch/link_ascii.py
```

Готовый файл: `build/switch/heroes5_game.nro`; для карты его кладут как
`switch/heroes5/heroes5.nro`.

`link_ascii.py` нужен на Windows, если путь к проекту содержит не-ASCII
символы: GNU ld не открывает такие пути, скрипт жёстко связывает объекты в
ASCII-каталог и запускает линковку оттуда.

## Что здесь лежит

- `host/` — Switch-хост: окно/EGL, ввод, звук, память, файлы, вотчдог,
  FSR1-апскейл, профиль, совместимость.
- `src/main.c` — точка входа NRO.
- `generate.py` — edition-glue и подготовка сгенерированного дерева.
- `switch-toolchain.cmake`, `build.ps1` — сборка devkitA64 + libnx.
- `third_party/zlib` — недостающий `inflateBack` для загрузчика ресурсов.
- `diag/`, `gfx/`, `time/`, `tools/` — диагностические и служебные цели.
