import os
import asyncio
import sqlite3
import serial

from math import isfinite
from time import monotonic
from datetime import datetime
from pathlib import Path
from io import BytesIO
from matplotlib.figure import Figure

from telegram import ReplyKeyboardMarkup
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, MessageHandler, filters


TOKEN = os.environ['BOT_TOKEN']
ADMIN = int(os.environ['ADMIN_ID'])
PORT = os.getenv('SERIAL_PORT', 'DEMO')
DEMO = PORT.upper() == 'DEMO'
PIN = '0630#'

menu = ReplyKeyboardMarkup([
    ['🖥 Состояние системы', '🚪 Управление дверью'],
    ['📋 История событий', '📊 График температуры'],
    ['❓ Помощь']
], resize_keyboard=True)

doors = ReplyKeyboardMarkup([
    ['🔓 Открыть', '🔒 Блокировать'],
    ['⬅️ Главное меню']
], resize_keyboard=True)

cancel = ReplyKeyboardMarkup([
    ['Отмена']
], resize_keyboard=True)


filename = 'demo.db' if DEMO else 'server_room.db'
db = sqlite3.connect(Path(__file__).with_name(filename))

db.execute('''
    CREATE TABLE IF NOT EXISTS temperatures (
        id INTEGER PRIMARY KEY,
        time TEXT,
        temperature REAL
    )
''')

db.execute('''
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY,
        time TEXT,
        event TEXT,
        message TEXT,
        pending INTEGER DEFAULT 0
    )
''')

db.commit()


data = dict(
    TEMP=None,
    HUMIDITY=None,
    LIGHT=None,
    STATE=None,
    TAMPER=None
)

port = None
last_seen = last_temp = 0

request = ''
request_until = blocked_until = 0
wrong = 0

reply = ''
command_id = 0
demo_until = 0

messages = {
    'SYSTEM_READY': 'Arduino запущена',
    'ACCESS_GRANTED': '✅ Доступ разрешён. Команда открытия двери',
    'DOOR_CLOSED': '🔒 Команда закрытия двери',
    'WRONG_PASSWORD': '⚠️ Неправильный пароль на клавиатуре',
    'SYSTEM_LOCKED': '🚨 Автоматическая блокировка на 30 секунд',
    'SYSTEM_UNLOCKED': '✅ Автоматическая блокировка снята',
    'DOOR_LOCKED': '🔒 Дверь заблокирована на 30 секунд',
    'DOOR_UNLOCKED': '✅ Блокировка двери снята',
    'TEMP_HIGH': '🔥 Критическая температура!',
    'TEMP_NORMAL': '✅ Температура нормализовалась',
    'TEMP_ERROR': '⚠️ Ошибка датчика температуры',
    'TAMPER_DETECTED': '🚨 Возможное вскрытие сервера!',
    'TAMPER_CLEARED': '✅ Тревога вскрытия снята'
}

states = dict(
    SYSTEM_READY=0,
    ACCESS_GRANTED=1,
    DOOR_CLOSED=0,
    WRONG_PASSWORD=2,
    SYSTEM_LOCKED=3,
    SYSTEM_UNLOCKED=0,
    DOOR_LOCKED=4,
    DOOR_UNLOCKED=0
)


def save(event, message, notify=True):
    db.execute(
        '''INSERT INTO events(time,event,message,pending)
           VALUES(?,?,?,?)''',
        (
            str(datetime.now())[:19],
            event,
            message,
            int(notify)
        )
    )
    db.commit()


def process(line):
    global last_seen, last_temp, reply

    if line.startswith((
        'TEMP:',
        'HUMIDITY:',
        'LIGHT:',
        'TAMPER:',
        'STATE:',
        'ACK:'
    )) or line in messages:

        print('Arduino ->', line, flush=True)

    if line.startswith(f'ACK:{command_id}:'):
        reply = line.split(':')[2]

    elif ':' in line:
        key, value = line.split(':', 1)

        if key not in data:
            return

        try:
            value = float(value)
        except ValueError:
            return

        last_seen = monotonic()
        data[key] = value if isfinite(value) else None

        if key == 'TEMP' and data[key] is not None:
            last_temp = monotonic()

            db.execute(
                'INSERT INTO temperatures(time,temperature) VALUES(?,?)',
                (str(datetime.now()), value)
            )
            db.commit()

    elif line in messages:
        last_seen = monotonic()

        if line == 'SYSTEM_READY':
            data.update(
                TEMP=None,
                HUMIDITY=None,
                LIGHT=None,
                TAMPER=None
            )
            last_temp = 0

        if line in states:
            data['STATE'] = states[line]

        if line == 'TEMP_ERROR':
            data['TEMP'] = None

        if line == 'TAMPER_DETECTED':
            data['TAMPER'] = 1

        if line == 'TAMPER_CLEARED':
            data['TAMPER'] = 0

        save(line, messages[line], line != 'SYSTEM_READY')


def online():
    return port is not None and monotonic() - last_seen < 8


async def read_arduino():
    global port, last_seen, last_temp

    while True:
        try:
            with serial.Serial(
                PORT, 9600,
                timeout=0,
                write_timeout=0.5
            ) as port:

                print('Arduino подключена:', PORT)
                buffer = b''

                while True:
                    buffer += port.read(port.in_waiting)

                    while b'\n' in buffer:
                        line, buffer = buffer.split(b'\n', 1)
                        process(line.decode(errors='ignore').strip())

                    if len(buffer) > 4096:
                        buffer = b''

                    await asyncio.sleep(0.1)

        except (OSError, serial.SerialException) as error:
            print('Нет связи:', error)

        finally:
            port = None
            last_seen = last_temp = 0

            for key in data:
                data[key] = None

        await asyncio.sleep(3)


async def monitor(app):
    global demo_until

    while True:

        if DEMO and demo_until and monotonic() >= demo_until:

            if data['STATE'] == 4:
                process('DOOR_UNLOCKED')
            else:
                process('DOOR_CLOSED')

            demo_until = 0

        row = db.execute('''
            SELECT id,time,message FROM events
            WHERE pending=1 ORDER BY id LIMIT 1
        ''').fetchone()

        if row:
            try:
                prefix = '[DEMO] ' if DEMO else ''

                await app.bot.send_message(
                    ADMIN,
                    f'{prefix}{row[2]}\n{row[1]}'
                )

                db.execute(
                    'UPDATE events SET pending=0 WHERE id=?',
                    (row[0],)
                )
                db.commit()

            except TelegramError:
                pass

        await asyncio.sleep(0.2 if DEMO else 0.5)


async def send(action):
    global reply, command_id, demo_until

    if DEMO:

        if data['STATE'] in (3, 4):
            return 'BLOCKED'

        if action == 'OPEN' and data['STATE'] != 0:
            return 'BUSY'

        if action == 'OPEN':
            process('ACCESS_GRANTED')
            demo_until = monotonic() + 3
        else:
            process('DOOR_LOCKED')
            demo_until = monotonic() + 30

        return 'OK'

    if not online():
        return 'NO_CONNECTION'

    command_id += 1
    reply = ''

    try:
        print(
            f'Python -> {action}:{command_id}:[PIN hidden]',
            flush=True
        )

        port.write(
            f'{action}:{command_id}:{PIN}\n'.encode()
        )

        for i in range(50):
            await asyncio.sleep(0.1)

            if reply:
                return reply

            if port is None:
                return 'NO_CONNECTION'

    except (OSError, serial.SerialException):
        return 'NO_CONNECTION'

    print('ACK timeout:', command_id, flush=True)
    return 'TIMEOUT'


def status():

    if not DEMO and not online():
        return f'🔴 Нет связи с Arduino ({PORT})'

    t = data['TEMP']
    h = data['HUMIDITY']
    light = data['LIGHT']
    state = data['STATE']
    tamper = data['TAMPER']

    if t is None or (not DEMO and monotonic()-last_temp > 8):
        temp = 'Нет данных'

    elif t <= 25:
        temp = f'{t}°C — 🟢 Норма'

    elif t < 30:
        temp = f'{t}°C — 🟡 Повышенная'

    else:
        temp = f'{t}°C — 🔴 Перегрев'

    door = {
        0: 'Закрыта',
        1: 'Открыта',
        2: 'Закрыта',
        3: 'Автоблокировка',
        4: 'Заблокирована'
    }.get(state, 'Нет данных')

    humidity = f'{h}%' if h is not None else 'Нет данных'

    lighting = (
        f'{light:.0f}/1023'
        if light is not None else 'Нет данных'
    )

    if tamper is None:
        alarm = 'Нет данных'
    elif tamper:
        alarm = '🚨 Тревога'
    else:
        alarm = 'Нет тревоги'

    if state is None:
        access = 'Нет данных'
    elif state in (3, 4):
        access = 'Заблокирован'
    else:
        access = 'Активен'

    return (
        f'🖥 SMART SERVER ROOM\n\n'
        f'🌡 {temp}\n'
        f'💧 Влажность: {humidity}\n'
        f'💡 Освещённость: {lighting}\n'
        f'🛡 Вскрытие: {alarm}\n'
        f'🚪 Дверь (по команде): {door}\n'
        f'🔐 Доступ: {access}\n'
        f'📡 Режим: {PORT}'
    )


async def graph(message):

    rows = db.execute('''
        SELECT temperature FROM temperatures
        ORDER BY id DESC LIMIT 60
    ''').fetchall()

    if not rows:
        await message.reply_text('Нет данных')
        return

    values = [r[0] for r in reversed(rows)]

    fig = Figure(figsize=(8, 4))
    ax = fig.subplots()

    ax.plot(values, marker='o')

    ax.axhline(
        25, color='orange', linestyle='--'
    )

    ax.axhline(
        30, color='red', linestyle='--'
    )

    ax.set(
        title='DEMO Temperature' if DEMO else 'Server Room Temperature',
        xlabel='Measurement',
        ylabel='Temperature (C)'
    )

    ax.grid(True)

    with BytesIO() as image:
        fig.savefig(image, format='png')
        image.seek(0)
        await message.reply_photo(image)



async def buttons(update, context):

    global request, request_until, wrong, blocked_until

    m = update.effective_message
    text = m.text

    if (
        update.effective_user.id != ADMIN
        or update.effective_chat.type != 'private'
    ):
        await m.reply_text('⛔ Доступ запрещён')
        return

    if text.startswith('/start') or text in (
        'Отмена', '⬅️ Главное меню'
    ):
        request = ''

        await m.reply_text(
            f'🖥 SMART SERVER ROOM\nРежим: {PORT}',
            reply_markup=menu
        )

    elif text == '🚪 Управление дверью':
        request = ''

        await m.reply_text(
            'Выберите действие',
            reply_markup=doors
        )

    elif text in ('🔓 Открыть', '🔒 Блокировать'):
        request = ''

        if monotonic() < blocked_until:

            await m.reply_text(
                '⛔ Удалённый доступ заблокирован на 30 секунд',
                reply_markup=doors
            )

        elif not DEMO and not online():

            await m.reply_text(
                'Нет связи с Arduino',
                reply_markup=doors
            )

        else:
            request = 'OPEN' if text == '🔓 Открыть' else 'LOCK'
            request_until = monotonic() + 60

            await m.reply_text(
                '🔐 Введите пароль с #',
                reply_markup=cancel
            )

    elif request:
        action = request
        request = ''

        try:
            await m.delete()
        except TelegramError:
            pass

        if monotonic() > request_until or monotonic() < blocked_until:

            answer = 'Запрос истёк или доступ заблокирован'

        elif text != PIN:

            wrong += 1

            save(
                'REMOTE_WRONG_PIN',
                '⚠️ Неправильный пароль в Telegram'
            )

            answer = '❌ Неправильный пароль'

            if wrong >= 3:
                wrong = 0
                blocked_until = monotonic() + 30

                answer = '⛔ Удалённый доступ заблокирован на 30 секунд'
                save('REMOTE_LOCKOUT', answer)

        else:
            wrong = 0
            result = await send(action)

            if result == 'OK':

                if action == 'OPEN':
                    answer = '✅ Команда открытия на 3 секунды принята'
                else:
                    answer = '✅ Дверь заблокирована на 30 секунд'

                save(
                    'REMOTE_' + action,
                    'Команда Telegram подтверждена: ' + action,
                    False
                )

            else:
                answer = {
                    'BLOCKED': '⛔ Дверь заблокирована',
                    'BUSY': 'Дверь занята',
                    'BAD_PIN': 'Arduino отклонила пароль',
                    'NO_CONNECTION': 'Нет связи с Arduino',
                    'TIMEOUT': 'Нет подтверждения от Arduino за 5 секунд. Проверьте состояние двери перед повтором.'
                }.get(result, 'Неизвестный ответ Arduino')

        await context.bot.send_message(
            ADMIN,
            ('[DEMO] ' if DEMO else '') + answer,
            reply_markup=doors
        )

    elif text == '🖥 Состояние системы':

        await m.reply_text(status())

    elif text == '📋 История событий':

        rows = db.execute('''
            SELECT time,message FROM events
            ORDER BY id DESC LIMIT 10
        ''').fetchall()

        result = '\n\n'.join(
            t + '\n' + s for t, s in rows
        )

        await m.reply_text(
            result or 'История пуста'
        )

    elif text == '📊 График температуры':

        await graph(m)

    elif text == '❓ Помощь':

        await m.reply_text(
            '🟢 До 25°C — норма\n'
            '🟡 Выше 25°C, ниже 30°C — предупреждение\n'
            '🔴 От 30°C — перегрев\n\n'
            'Дверь открывается на 3 секунды.\n'
            'Блокировка двери длится 30 секунд.\n'
            'Каждая команда требует пароль.\n'
            'DEMO — имитация.'
        )

    else:

        await m.reply_text(
            'Выберите действие',
            reply_markup=menu
        )


async def start(app):

    if DEMO:
        for line in (
            'SYSTEM_READY',
            'TEMP:24',
            'HUMIDITY:45',
            'LIGHT:240',
            'TAMPER:0'
        ):
            process(line)

    tasks = [
        asyncio.create_task(monitor(app))
    ]

    if not DEMO:
        tasks.append(
            asyncio.create_task(read_arduino())
        )

    app.bot_data['tasks'] = tasks

    print('Telegram запущен:', PORT)


async def stop(app):

    for task in app.bot_data['tasks']:
        task.cancel()

    await asyncio.gather(
        *app.bot_data['tasks'],
        return_exceptions=True
    )


if __name__ == '__main__':

    asyncio.set_event_loop(asyncio.new_event_loop())

    app = (
        Application.builder()
        .token(TOKEN)
        .post_init(start)
        .post_stop(stop)
        .build()
    )

    app.add_handler(
        CommandHandler('start', buttons)
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            buttons
        )
    )

    try:
        app.run_polling()
    finally:
        db.close()
