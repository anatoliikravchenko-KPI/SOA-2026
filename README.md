# Manufacturing System

## Що реалізовано

- Реєстрація замовлень і пакетів друку.
- Облік машин, планування запусків та резервування.
- Демонстраційний початок і завершення друку.
- Реєстрація деталей та постобробки.
- Огляди й рішення про випуск.
- Перевірка готовності та завершення замовлень.
- Наскрізна простежуваність через API.
- Серверна оркестрація до реєстрації деталей.
- Подієві аудит і демонстраційні сповіщення через RabbitMQ.

**Стек:** Python, FastAPI, Pydantic, HTTPX, SQLite, RabbitMQ, Pika,
Docker Compose.

## Компоненти та документація API

| Компонент | Призначення | Swagger UI |
|---|---|---|
| order-service | Замовлення та завершення | http://localhost:8001/docs |
| preparation-service | Пакети друку та погодження | http://localhost:8002/docs |
| production-service | Машини, запуски, деталі | http://localhost:8003/docs |
| quality-service | Огляди та випуск | http://localhost:8004/docs |
| history-service | Простежуваність | http://localhost:8005/docs |
| workflow-service | Демонстраційна оркестрація | http://localhost:8006/docs |

Також запускаються `outbox-publisher`, `audit-worker`,
`notification-worker` і `rabbitmq`.

OpenAPI кожного HTTP-сервісу доступна за `/openapi.json`.
Не всі бізнес-помилки та агреговані відповіді повністю описані у схемах.

## Запуск

Потрібні Docker і Docker Compose. Виконуйте команди
з каталогу `manufacturing-system`:

```bash
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

Перевірка API після завершення запуску:

```bash
for port in 8001 8002 8003 8004 8005 8006; do
    printf '\nПорт %s: ' "$port"
    curl --fail --silent --show-error "http://localhost:$port/health"
    printf '\n'
done
```

У Codespaces відкрийте потрібний порт через вкладку **Ports**
та додайте `/docs` до адреси. Залишайте порти **Private**.

`404` на `/` є нормальною: використовуйте `/docs` або `/health`.
`/health` не перевіряє готовність усіх залежностей.

RabbitMQ Management: http://localhost:15672.
Навчальні облікові дані визначені в `compose.yaml`.

## Демонстраційний цикл

Операції можна виконувати через Swagger UI:

1. `POST /machines` — створити машину.
2. `POST /workflows` — передати параметри замовлення,
   ідентифікатор машини, унікальний `request_key` і `demo_mode: true`.
3. `POST /workflows/{workflow_id}/execute` — виконати workflow.
4. Взяти `order_id` та `part_ids` із поля `context`.
5. Для кожної деталі:
   - `POST /parts/{part_id}/postprocess` — тіло з полем `method`;
   - `POST /inspections` — огляд із результатом `passed`;
   - `POST /releases` — рішення про випуск.
6. `GET /orders/{order_id}/readiness` — перевірити готовність.
7. `POST /orders/{order_id}/complete` — завершити замовлення.
8. `GET /traceability/parts/{part_id}` — отримати історію.

Матеріал пакета повинен відповідати матеріалу машини.

**Workflow completed — не завершене замовлення.**
Оркестратор завершується після реєстрації надрукованих деталей.

Випуск потребує постобробки та успішного останнього огляду.
Статус `released` належить рішенню якості; деталь залишається
`postprocessed`.

Завершення замовлення потребує точної кількості деталей,
готовності кожної та випуску за її останнім оглядом.

## Координація та надійність

**Оркестрація:** workflow-service послідовно викликає замовлення,
підготовку й виробництво. Зберігає крок, контекст і помилку.

Стани: `pending`, `running`, `completed`, `failed`, `needs_review`.
HTTP `200` повертає стан процесу, а не обов’язково бізнес-успіх.
Повтори створення захищено `request_key`.
Автоматичних компенсацій і відновлення немає.

**Хореографія:** огляд і подія `inspection.recorded` записуються
однією транзакцією. Publisher передає подію в RabbitMQ,
а дві незалежні черги доставляють її аудиту та сповіщенням.

Споживачі підтверджують повідомлення після транзакції
та усувають дублікати за `event_id`.
Сповіщення для `failed` лише записується в БД — email не надсилається.

Сервіси знаходять залежності через DNS Docker за іменами.
Внутрішній HTTP-порт — `8000`, AMQP — `rabbitmq:5672`.

## Тестування

Наскрізні тести потребують запущеного стека та створюють
демонстраційні записи.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

python -m unittest discover -s tests -p 'test_scenarios.py' -v
python -m unittest discover -s tests -p 'test_orchestration.py' -v
python -m unittest discover -s tests -p 'test_full_cycle.py' -v
python -m unittest discover -s tests -p 'test_concurrency.py' -v
```

Результати проходження визначаються виводом тестів.
Для окремих перевірок відмов спочатку перегляньте
`tests/isolated/test_dependency_failures.py` та його вимоги.

## Журнали та зупинка

```bash
docker compose logs --tail=100
docker compose logs -f outbox-publisher audit-worker notification-worker
docker compose stop
docker compose start
docker compose down
```

`Ctrl+C` завершує перегляд журналів, не зупиняючи контейнери.

SQLite та дані RabbitMQ зберігаються в bind mounts під `data/`.
`docker compose down` їх не видаляє.
history-service власної БД не має.

