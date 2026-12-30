<p align="center">
  <img width="100%" src="docs/images/banner.svg" alt="ZPDA — Сеть КПК по мотивам S.T.A.L.K.E.R." />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/PySide6-Qt-41CD52?style=flat-square&logo=qt&logoColor=white" alt="PySide6" />
  <img src="https://img.shields.io/badge/TCP-Binary%20Protocol-2ea043?style=flat-square" alt="TCP Binary Protocol" />
  <img src="https://img.shields.io/badge/CRC32-Hex%20Inspector-1f6feb?style=flat-square" alt="Hex Inspector" />
</p>

<p align="center">
  <a href="#запуск-и-проверка">Запуск и проверка</a> &nbsp;·&nbsp;
  <a href="#протокол">Протокол</a> &nbsp;·&nbsp;
  <a href="#где-смотреть-код">Где смотреть код</a> &nbsp;·&nbsp;
  <a href="#галерея-и-схемы">Галерея и схемы</a>
</p>

Один участник посылает SOS. На картах остальных появляется маяк с координатами и обратным отсчётом. На сигнал можно откликнуться, а когда время выйдет, сервер сам уберёт метку у всех.

К одному TCP-серверу по протоколу **ZPDA** подключаются графический КПК на PySide6 и консольный терминал. На вкладке **F5 · Отладка** можно выбрать запрос и посмотреть, какие байты ушли по сети.

<p align="center">
  <img src="docs/images/scr1_pda_map_sos.png" width="96%" alt="Карта КПК с активным сигналом SOS, списком откликнувшихся и временем жизни меток" />
</p>

## Запуск и проверка

Для сервера и консольного клиента достаточно Python 3.10+ без сторонних пакетов. В первом терминале из корня проекта запустите сервер:

```sh
python pda_server.py --host 127.0.0.1 --port 9191
```

Во втором подключите клиента:

```sh
python pda_cli.py --callsign Wolf
```

В третьем подключите второго участника: `python pda_cli.py --callsign Fox`.

1. В терминале **Wolf** введите `move 200 320`, затем `sos Нужна помощь ttl=30`.
2. В окне **Fox** появится сигнал с номером. Ответьте командой `resp 1`, подставив номер маяка.
3. Через 30 секунд сервер разошлёт событие `MARKER_DEL`. Включить вывод байтов можно командой `debug on`, выйти из клиента — `quit`.

**Графическое демо на Windows.** В отдельном окружении Python установите зависимости и запустите [лаунчер](launch_demo.py). Он откроет два КПК и консольный клиент. Если на порту 9191 ещё нет сервера, лаунчер запустит и его.

```sh
python -m pip install -r requirements.txt
python launch_demo.py
```

## Протокол

От команды до события:

- [Разбор кадра](protocol.py#L384). TCP может разбить одно сообщение на несколько частей или доставить несколько сообщений за раз. Клиент и сервер сначала читают 28 байт заголовка, затем по указанным длинам дочитывают метаданные, полезную нагрузку и 4 байта CRC32. [Схема полей](docs/images/fig2_protocol_header.png).
- [Сервер](pda_server.py) обрабатывает каждое соединение в отдельном потоке. Общие сообщения получают все участники, сообщения группировки — её участники, личные — отправитель и адресат.
- [Клиент](pda_client.py) сопоставляет ответ с запросом по `req_id`. Событие с флагом `FLAG_EVENT` обрабатывается отдельно: входящий SOS не мешает дождаться ответа на запрос файла.
- [Общее состояние](world_state.py) хранит участников, метки и файлы в памяти. Сервер раз в секунду проверяет сроки жизни и сообщает клиентам об исчезнувших метках. [Диаграмма обмена](docs/images/fig3_sequence.png).

## Где смотреть код

| Компонент | Файл |
| --- | --- |
| Бинарный протокол и сборка TCP-кадра | [`protocol.py`](protocol.py#L384) |
| Многопоточный TCP-сервер и маршрутизация | [`pda_server.py`](pda_server.py) |
| Клиент с `req_id` и событиями `FLAG_EVENT` | [`pda_client.py`](pda_client.py) |
| Состояние мира и TTL меток | [`world_state.py`](world_state.py) |
| Интеграционные тесты протокола | [`test_zpda.py`](test_zpda.py) |

## Галерея и схемы

<details>
<summary>Показать чат, обмен файлами, hex-инспектор и схемы протокола</summary>
<br />

**Сетевой чат**

<img src="docs/images/scr2_pda_network_chat.png" width="100%" alt="Чат ZPDA" />

**Обмен файлами**

<img src="docs/images/scr3_pda_files.png" width="100%" alt="Обмен файлами ZPDA" />

**Инспектор бинарных кадров (F5 · Отладка)**

<img src="docs/images/scr4_pda_hex_inspector.png" width="100%" alt="Hex-инспектор кадров ZPDA" />

**Архитектура сети**

<img src="docs/images/fig1_architecture.png" width="100%" alt="Архитектура сети ZPDA" />

**Формат заголовка кадра (28 байт + CRC32)**

<img src="docs/images/fig2_protocol_header.png" width="100%" alt="Схема заголовка протокола ZPDA" />

</details>

## Проверка и ограничения

```sh
python -m unittest -v test_zpda.py
```

[10 тестов](test_zpda.py) поднимают сервер на свободном порту `127.0.0.1`. Среди сценариев — чтение кадра по три байта, пять кадров в одной отправке, продолжение работы после ошибки CRC32, передача файла и отключение клиента без команды выхода.

**Ограничения.** Это демонстрация для локальной сети. Позывной отличает участников, но не подтверждает личность. Трафик не шифруется. После перезапуска сервера метки и файлы не сохраняются.

## Графика и шрифты

Неофициальный проект по мотивам S.T.A.L.K.E.R. Источники карты, портретов и значков: [S.T.A.L.K.E.R. Wiki](https://stalker.fandom.com/) и [thexii/stalker-map](https://github.com/thexii/stalker-map). Текстура корпуса — [ambientCG Metal038](https://ambientcg.com/view?id=Metal038). Ссылки на отдельные файлы собраны в [скрипте загрузки](tools/fetch_open_assets.py). Графика принадлежит её правообладателям.

Шрифты ParaType: [PT Sans Narrow](assets/fonts/OFL-ptsansnarrow.txt) и [PT Mono](assets/fonts/OFL-ptmono.txt), SIL Open Font License 1.1.

---

<p align="center">
  <a href="https://github.com/SlyqeN">← Все проекты в профиле @SlyqeN</a>
</p>
