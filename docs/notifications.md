# Notifications

Real OpenStack services announce what they do on a message bus. Software that
follows a cloud, such as Waldur's OpenStack notification listener, reads those
messages instead of polling the APIs. The emulator sends the same messages, so
such software can be tested in CI and shown in a demo without a real cloud.

## Turning them on

Give the emulator an AMQP broker:

```bash
docker run -d -p 5672:5672 rabbitmq:4
openstack-emulator --notification-url amqp://guest:guest@localhost:5672// \
  --notification-topics waldur
```

| Variable | Flag | Default | Purpose |
|---|---|---|---|
| `EMULATOR_NOTIFICATION_URL` | `--notification-url` | none | The broker. Without it nothing is sent |
| `EMULATOR_NOTIFICATION_TOPICS` | `--notification-topics` | `notifications` | Comma-separated topics, each a queue named `<topic>.info` |
| `EMULATOR_NOTIFICATION_DELAY_SECONDS` | | `1` | Time between a change and its message |
| `EMULATOR_NOTIFICATION_DURABLE` | | `true` | Declare durable exchanges and queues |

Put a URL with a real password in the variable: a flag shows in process lists.

- The delay stands in for the time a real service works after it has answered the
  API call. At `0`, a client can hear about its own server before the response
  that tells it the server's ID.
- RabbitMQ 4.3 and later refuse non-durable queues by default. Set
  `EMULATOR_NOTIFICATION_DURABLE=false` to imitate a cloud that still uses them.
- While the broker is unreachable, up to 10,000 messages wait for it, in memory.
- If the queue exists with other properties, RabbitMQ refuses the declaration.
  `GET /notifications/status` then shows the reason in `last_error`.

On Kubernetes, use the chart's `notifications` values; see the
[Kubernetes guide](./kubernetes.md#notifications).

## What is sent

Messages use oslo.messaging's `messagingv2` format, on each service's own topic
exchange: `nova`, `neutron`, and `openstack` for Cinder. The routing key and the
queue are both `<topic>.info`.

| Service | Events |
|---|---|
| Nova | `compute.instance.<action>.end` for `create`, `shutdown`, `delete`, `power_on`, `power_off`, `reboot`, `pause`, `unpause`, `suspend`, `resume`, `shelve`, `unshelve`, `rescue`, `unrescue`, `finish_resize`, `resize.confirm`, `resize.revert`; also `compute.instance.volume.attach` and `.detach` |
| Cinder | `volume.<action>.end` for `create`, `update`, `resize`, `attach`, `detach`, `delete`, `transfer.create`, `transfer.accept`, `transfer.delete`; also `volume.retype` |
| Neutron | `network`, `subnet` and `port` with `.create.end`, `.update.end`, `.delete.end` |

Payloads and order follow a recording of OpenStack 2024.1, kept in
`tests/data/notifications-2024.1.json` and compared by the tests. For example,
deleting a server sends the ports' and volumes' events first and
`compute.instance.delete.end` last.

Differences from a real cloud:

- Only `*.end` events are sent, not `*.start`, `scheduler.*` or `compute.instance.exists`.
- Snapshots, backups, images, routers, floating IPs and security groups send nothing.
- Building a server or a volume takes no time and never fails. A real server's port
  events come when its build starts, possibly minutes before
  `compute.instance.create.end`. A failed server build sends `create.error`
  instead, and a failed volume build nothing.
- Shelving sends only `shelve`. By default, a real cloud also offloads the server and
  sends `shelve_offload`, with `volume.detach.end` for each volume, though the volume
  stays reserved.
- A resize sends only its last step, `finish_resize`, without `resize.prep` and `resize`.
- Loading a preset sends nothing: it describes a cloud that already exists.

Some behaviour that looks like a gap is the same in a real cloud:

- Ports made for routers and floating IPs, and subnets deleted along with their
  network, are not announced: Neutron announces only what its API was asked to do.
- Setting only a volume's metadata, renaming a server and resetting a server's state
  are not announced (Nova has `notify_on_state_change` for the last two, off by default).
- A real Nova can send `compute.instance.delete.end` for a deletion that failed, when
  the server's host is down or it has none. [Send one by hand](#breaking-them) to test
  this.

## Watching them

The Status UI shows them live at <http://localhost:10000/notifications>. Over HTTP,
the Scenarios service keeps the last 1,000:

```bash
curl http://localhost:8999/notifications | jq
curl 'http://localhost:8999/notifications?event_type=compute.instance.*' | jq
curl 'http://localhost:8999/notifications?after=42' | jq   # newer than sequence 42
curl http://localhost:8999/notifications/status | jq
curl -X DELETE http://localhost:8999/notifications         # empty the log
```

The log works without a broker too, so a test can check what would have been sent.
Each entry has a `status`: `queued`, `published`, `lost` or `no_broker`.

## Breaking them

These [scenarios](./scenarios.md) affect only notifications; API calls keep working:

| Scenario | Effect |
|---|---|
| `notifications_lost` | Changes happen, nothing is sent |
| `notifications_delayed` | Messages arrive 20-40 seconds late, and out of order |
| `notifications_duplicated` | Every message arrives twice |
| `notifications_malformed` | Messages arrive with an unreadable body |

```bash
curl -X POST http://localhost:8999/scenarios/notifications_lost/enable
```

A custom scenario can be narrower. `affectedResources` takes event types, with `*`
as a wildcard, and `failureProbability` the share of them to affect. This one makes
a server's creation arrive after its deletion:

```bash
curl -X POST http://localhost:8999/scenarios/custom \
  -H "Content-Type: application/json" \
  -d '{
    "id": "late_creation",
    "name": "Late creation",
    "description": "Creations arrive ten seconds late",
    "category": "message_queue",
    "failureType": "notification_delayed",
    "failureConfig": {"affectedResources": ["compute.instance.create.*"]},
    "loadProfile": {"minDelayMs": 10000, "maxDelayMs": 10000}
  }'
curl -X POST http://localhost:8999/scenarios/late_creation/enable
```

You can also send a message by hand. Nothing changes in the emulator, so the message
can be false, for instance that a running server was deleted:

```bash
curl -X POST http://localhost:8999/notifications \
  -H "Content-Type: application/json" \
  -d '{"eventType": "compute.instance.delete.end", "resourceId": "<server id>"}'
```

Give `payload` instead of `resourceId` to send any payload as it is.

## In CI

The emulator needs no start order: messages wait until the broker is there. In a
GitLab job, both run as services:

```yaml
variables:
  # Lets the service containers reach each other
  FF_NETWORK_PER_BUILD: "true"
  EMULATOR_NOTIFICATION_URL: amqp://guest:guest@rabbitmq:5672//
  EMULATOR_NOTIFICATION_TOPICS: waldur
services:
  - name: rabbitmq:4
    alias: rabbitmq
  - name: opennode/openstack-emulator:latest
    alias: openstack-emulator
```

The flag is for the Docker executor; on Kubernetes, services share one pod. If the
services cannot reach each other, leave out the broker: read
`http://openstack-emulator:8999/notifications` in the test and hand each `message`
to the code under test.

## In a demo

`examples/docker-compose.notifications.yml` starts the emulator with a RabbitMQ:

```bash
docker compose -f examples/docker-compose.notifications.yml up --build
```

1. With a Waldur that has the notification listener, point its
   `NOTIFICATION_LISTENER_URLS` at the broker,
   `amqp://openstack:openstack@localhost:5672//`, and run
   `waldur openstack_notification_listener`.
2. Open <http://localhost:10000/notifications> next to Waldur.
3. In the Status UI, log in with the name of the Waldur tenant's project under
   *Project*, and create a server on one of its networks. Its messages appear at
   once, and the server in Waldur shortly after.
4. Stop RabbitMQ, make another change, and start RabbitMQ again. The message
   arrives late rather than never.
5. Enable *Notifications Lost* on the Scenarios page and delete a volume. Waldur
   keeps showing it until its next periodic pull.
