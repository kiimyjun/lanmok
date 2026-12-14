#!/usr/bin/env python3
"""
LAN 오목 - 같은 네트워크의 상대와 터미널에서 두는 2인 오목

  방 만들기(초대):  python omok.py host [--name 이름]
  방 참가하기:      python omok.py join              (자동 검색)
                    python omok.py join 192.168.0.10 (IP 직접 입력)
  코드 없이 참가:   nc 192.168.0.10 50007            (Mac/Linux 기본 내장)
                    curl telnet://192.168.0.10:50007 (Windows 10/11 기본 내장)

조작: 방향키로 커서를 옮기고 Enter/Space로 착수
      또는 좌표(예: H8)를 입력하고 Enter
표준 라이브러리만 사용합니다 (Python 3.7+).
"""
import argparse
import getpass
import json
import os
import re
import socket
import sys
import threading
import time

if os.name == "nt":
    import msvcrt
else:
    import select
    import termios

SIZE = 15
GAME_PORT = 50007      # TCP: 실제 게임 통신
DISC_PORT = 50008      # UDP: 방 찾기(브로드캐스트)
APP_ID = "lan-omok"
COLS = "ABCDEFGHIJKLMNO"
EMPTY, BLACK, WHITE = 0, 1, 2
LETTER = {EMPTY: ".", BLACK: "X", WHITE: "O"}
FG = {BLACK: "\033[1;36m", WHITE: "\033[1;33m"}
COLOR_NAME = {BLACK: "흑(X)", WHITE: "백(O)"}
CLEAR = "\033[H\033[J"
HELP = "  방향키: 이동 · Enter/Space: 착수 · 좌표 입력(예: H8) · q: 나가기\n"
ARROWS = {"UP": (0, -1), "DOWN": (0, 1), "LEFT": (-1, 0), "RIGHT": (1, 0)}


# ---------------------------------------------------------------- 네트워크
class Conn:
    """TCP 소켓 위에서 JSON 한 줄 = 메시지 하나로 주고받는 래퍼"""

    def __init__(self, sock):
        self.sock = sock
        self.reader = sock.makefile("r", encoding="utf-8")

    def send(self, **msg):
        try:
            data = json.dumps(msg, ensure_ascii=False) + "\n"
            self.sock.sendall(data.encode("utf-8"))
        except OSError:
            pass

    def recv(self):
        try:
            line = self.reader.readline()
        except OSError:
            return None
        if not line:
            return None
        try:
            return json.loads(line)
        except ValueError:
            return None

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # 실제로 패킷을 보내지 않고 경로만 확인
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def beacon(name, port, stop):
    """방이 열려 있는 동안 1초마다 '여기 방 있어요' 신호를 브로드캐스트"""
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    msg = json.dumps({"app": APP_ID, "name": name, "port": port}).encode()
    while not stop.is_set():
        try:
            u.sendto(msg, ("<broadcast>", DISC_PORT))
        except OSError:
            pass
        stop.wait(1)
    u.close()


def discover(timeout=3.0):
    """브로드캐스트 신호를 잠시 듣고 발견한 방 목록을 돌려줌"""
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    u.bind(("", DISC_PORT))
    u.settimeout(0.5)
    rooms = {}
    end = time.time() + timeout
    while time.time() < end:
        try:
            data, addr = u.recvfrom(1024)
        except socket.timeout:
            continue
        try:
            info = json.loads(data)
        except ValueError:
            continue
        if info.get("app") == APP_ID:
            rooms[(addr[0], int(info["port"]))] = info.get("name", "?")
    u.close()
    return rooms


# ---------------------------------------------------------------- 키 입력
class KeyInput:
    """한 글자씩 즉시 읽는 모드 (Windows/Mac/Linux 공통)"""

    def __enter__(self):
        if os.name == "nt":
            while msvcrt.kbhit():           # 기다리는 동안 눌린 키는 버림
                msvcrt.getwch()
        else:
            self.fd = sys.stdin.fileno()
            self.old = termios.tcgetattr(self.fd)
            new = termios.tcgetattr(self.fd)
            new[3] &= ~(termios.ICANON | termios.ECHO)
            new[6][termios.VMIN], new[6][termios.VTIME] = 1, 0
            termios.tcsetattr(self.fd, termios.TCSANOW, new)
            termios.tcflush(self.fd, termios.TCIFLUSH)
        sys.stdout.write("\033[?25l")       # 깜빡이는 커서 숨기기
        sys.stdout.flush()
        return self

    def __exit__(self, *exc):
        if os.name != "nt":
            termios.tcsetattr(self.fd, termios.TCSANOW, self.old)
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()

    def _byte(self, wait=None):
        if wait is not None and not select.select([self.fd], [], [], wait)[0]:
            return b""
        return os.read(self.fd, 1)

    def read(self):
        if os.name == "nt":
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                return {"H": "UP", "P": "DOWN", "K": "LEFT", "M": "RIGHT"}.get(msvcrt.getwch(), "")
            if ch == "\x03":
                raise KeyboardInterrupt
            return {"\r": "ENTER", " ": "SPACE", "\x08": "BACKSPACE", "\x1b": "ESC"}.get(ch, ch)
        ch = self._byte()
        if ch == b"\x1b":
            if self._byte(0.05) in (b"[", b"O"):
                return {b"A": "UP", b"B": "DOWN", b"C": "RIGHT", b"D": "LEFT"}.get(self._byte(0.05), "")
            return "ESC"
        return {b"\r": "ENTER", b"\n": "ENTER", b" ": "SPACE",
                b"\x7f": "BACKSPACE", b"\x08": "BACKSPACE"}.get(ch, ch.decode("utf-8", "ignore"))


# ---------------------------------------------------------------- 게임 로직
def parse_move(s):
    s = s.strip().upper().replace(" ", "")
    if len(s) < 2 or s[0] not in COLS or not s[1:].isdigit():
        return None
    x, y = COLS.index(s[0]), int(s[1:]) - 1
    if not 0 <= y < SIZE:
        return None
    return x, y


def is_win(board, x, y, color):
    for dx, dy in ((1, 0), (0, 1), (1, 1), (1, -1)):
        count = 1
        for sign in (1, -1):
            nx, ny = x + dx * sign, y + dy * sign
            while 0 <= nx < SIZE and 0 <= ny < SIZE and board[ny][nx] == color:
                count += 1
                nx += dx * sign
                ny += dy * sign
        if count >= 5:
            return True
    return False


def move_cursor(cur, key):
    dx, dy = ARROWS[key]
    cur[0] = min(SIZE - 1, max(0, cur[0] + dx))
    cur[1] = min(SIZE - 1, max(0, cur[1] + dy))


def board_text(board, last, viewer, names, cursor=None):
    lines = [f"  {COLOR_NAME[BLACK]}: {names[BLACK]}    {COLOR_NAME[WHITE]}: {names[WHITE]}"
             f"    (나는 {COLOR_NAME[viewer]})", "", "    " + " ".join(COLS)]
    for y in range(SIZE):
        cells = []
        for x in range(SIZE):
            v = board[y][x]
            style, ch = FG.get(v, ""), LETTER[v]
            if cursor == (x, y):
                style += "\033[42m"                   # 커서: 초록 배경
                if v == EMPTY:
                    ch = "+"
            elif last == (x, y):
                style += "\033[7m"                    # 마지막 수: 반전
            cells.append(style + ch + "\033[0m" if style else ch)
        lines.append(f"{y + 1:>3} " + " ".join(cells))
    return "\n".join(lines) + "\n\n"


def render(board, last, me, names, cursor=None, footer=""):
    sys.stdout.write(CLEAR + board_text(board, last, me, names, cursor) + footer)
    sys.stdout.flush()


def local_move(board, last, me, names, cur):
    """내 차례의 수를 입력받음. 나가기를 고르면 None. cur는 [x, y] 커서(갱신됨)"""
    if not sys.stdin.isatty():                      # 파이프 입력 등: 줄 단위 입력
        render(board, last, me, names, tuple(cur))
        while True:
            s = input("당신 차례입니다 (예: H8, 빈 Enter = 커서 위치, q = 나가기) > ")
            if s.strip().lower() in ("q", "quit", "exit"):
                return None
            pos = tuple(cur) if not s.strip() else parse_move(s)
            if pos is None:
                print("  형식이 올바르지 않아요. 열(A~O)+행(1~15), 예: H8")
            elif board[pos[1]][pos[0]] != EMPTY:
                print("  이미 돌이 있는 자리예요.")
            else:
                return pos

    buf, msg = "", ""
    with KeyInput() as keys:
        while True:
            footer = (HELP + "  당신 차례입니다.  좌표 입력: " + (buf or "-") + "\n"
                      + (f"  {msg}\n" if msg else ""))
            render(board, last, me, names, tuple(cur), footer)
            msg = ""
            k = keys.read()
            if k in ARROWS:
                move_cursor(cur, k)
                buf = ""
            elif k in ("ENTER", "SPACE"):
                if buf:
                    pos, buf = parse_move(buf), ""
                    if pos is None:
                        msg = "형식이 올바르지 않아요. 열(A~O)+행(1~15), 예: H8"
                        continue
                    cur[:] = pos
                if board[cur[1]][cur[0]] != EMPTY:
                    msg = "이미 돌이 있는 자리예요."
                    continue
                return tuple(cur)
            elif k == "BACKSPACE":
                buf = buf[:-1]
            elif k == "ESC":
                buf = ""
            elif len(k) == 1:
                c = k.upper()
                if c == "Q" and not buf:
                    render(board, last, me, names, tuple(cur), "  정말 나가시겠어요? (y/n)\n")
                    if keys.read().lower() == "y":
                        return None
                    continue
                if c in COLS:
                    buf = c                         # 열 글자는 새 좌표의 시작
                elif c.isdigit() and buf and len(buf) < 3:
                    buf += c
                else:
                    continue
                pos = parse_move(buf)
                if pos:
                    cur[:] = pos                    # 입력하는 대로 커서가 따라감


def play(conn, me, names):
    board = [[EMPTY] * SIZE for _ in range(SIZE)]
    turn, last, moves, cur = BLACK, None, 0, [SIZE // 2, SIZE // 2]
    try:
        while True:
            if turn == me:
                pos = local_move(board, last, me, names, cur)
                if pos is None:
                    conn.send(type="quit")
                    print("게임을 나갔습니다.")
                    return
                x, y = pos
                conn.send(type="move", x=x, y=y)
            else:
                render(board, last, me, names, footer=f"{names[turn]} 님이 생각하는 중...\n")
                msg = conn.recv()
                if msg is None:
                    print("상대와의 연결이 끊어졌습니다.")
                    return
                if msg.get("type") == "quit":
                    print("상대가 게임을 나갔습니다.")
                    return
                if msg.get("type") != "move":
                    continue
                x, y = int(msg["x"]), int(msg["y"])
                if not (0 <= x < SIZE and 0 <= y < SIZE) or board[y][x] != EMPTY:
                    print("잘못된 수를 받았습니다. 게임을 종료합니다.")
                    return

            board[y][x] = turn
            last = (x, y)
            cur[:] = [x, y]                         # 커서는 방금 둔 수 근처에서 시작
            moves += 1
            won = is_win(board, x, y, turn)
            if won or moves == SIZE * SIZE:
                result = ("무승부입니다." if not won else
                          "🎉 승리했습니다!" if turn == me else "패배했습니다. 다음엔 이길 거예요!")
                render(board, last, me, names, footer=result + "\n")
                return
            turn = WHITE if turn == BLACK else BLACK
    except (KeyboardInterrupt, EOFError):
        conn.send(type="quit")
        print("\n게임을 나갔습니다.")
    finally:
        conn.close()


# ---------------------------------------------------------------- 코드 없는 참가자 (nc/curl)
def is_omok_client(sock):
    """omok.py 참가자는 접속하자마자 JSON을 보내고, nc 참가자는 아무것도 보내지 않음"""
    sock.settimeout(1.5)
    try:
        first = sock.recv(1, socket.MSG_PEEK)
    except OSError:
        first = b""
    sock.settimeout(None)
    return first == b"{"


def strip_telnet(data):
    """curl telnet:// 이나 telnet 클라이언트가 보내는 협상 바이트(IAC ...)를 제거"""
    out, i = bytearray(), 0
    while i < len(data):
        if data[i] == 255 and i + 1 < len(data):
            cmd = data[i + 1]
            if cmd in (251, 252, 253, 254):      # WILL/WONT/DO/DONT + 옵션
                i += 3
            elif cmd == 250:                      # SB ... SE
                end = data.find(b"\xff\xf0", i)
                i = len(data) if end < 0 else end + 2
            else:
                i += 2
        else:
            out.append(data[i])
            i += 1
    return bytes(out)


class LineReader:
    """nc/curl/telnet 참가자의 입력을 한 줄씩 읽음"""

    def __init__(self, sock):
        self.sock, self.buf = sock, b""

    def readline(self):
        while b"\n" not in self.buf and b"\r" not in self.buf:
            data = self.sock.recv(1024)
            if not data:
                return ""
            self.buf += strip_telnet(data)
        i = min(p for p in (self.buf.find(b"\n"), self.buf.find(b"\r")) if p >= 0)
        line, self.buf = self.buf[:i], self.buf[i + 1:].lstrip(b"\r\n\x00")
        return line.replace(b"\x00", b"").decode("utf-8", errors="replace") + "\n"


def play_vs_nc(sock, host_name):
    """코드 없이 nc로 들어온 참가자와 대국. 방장 쪽이 화면 그리기와 입력 처리를 모두 맡음"""
    reader = LineReader(sock)

    def out(text):
        try:
            sock.sendall(text.replace("\n", "\r\n").encode("utf-8"))
        except OSError:
            pass

    def ask(prompt):
        out(prompt)
        try:
            line = reader.readline()
        except OSError:
            return None
        return line.strip(" \t\r\n") if line else None

    out("LAN 오목에 오신 것을 환영합니다! (나가려면 q 또는 Ctrl+C)\n")
    guest = ask("이름을 입력하세요 > ")
    if guest is None:
        print("상대와의 연결이 끊어졌습니다.")
        return
    names = {BLACK: host_name, WHITE: guest or "손님"}
    board = [[EMPTY] * SIZE for _ in range(SIZE)]
    turn, last, moves = BLACK, None, 0
    cur, rcur = [SIZE // 2, SIZE // 2], [SIZE // 2, SIZE // 2]
    remote_help = ("  좌표(예: H8) 입력 후 Enter · 방향키 누르고 Enter = 커서 이동"
                   " · 빈 Enter = 커서 위치에 착수 · q = 나가기\n")

    try:
        while True:
            if turn == BLACK:
                out(CLEAR + board_text(board, last, WHITE, names)
                    + f"{host_name} 님이 생각하는 중...\n")
                pos = local_move(board, last, BLACK, names, cur)
                if pos is None:
                    out("\n상대가 게임을 나갔습니다.\n")
                    print("게임을 나갔습니다.")
                    return
            else:
                render(board, last, BLACK, names, footer=f"{names[WHITE]} 님이 생각하는 중...\n")
                note = ""
                while True:
                    out(CLEAR + board_text(board, last, WHITE, names, tuple(rcur)) + remote_help + note)
                    s = ask("당신 차례입니다 > ")
                    note = ""
                    if s is None:
                        print("상대와의 연결이 끊어졌습니다.")
                        return
                    if s.lower() in ("q", "quit", "exit"):
                        out("게임을 나갔습니다.\n")
                        print("상대가 게임을 나갔습니다.")
                        return
                    arrows = re.findall(r"\x1b[\[O]([ABCD])", s)
                    if arrows:                       # 방향키 입력은 커서만 이동
                        for a in arrows:
                            move_cursor(rcur, {"A": "UP", "B": "DOWN", "C": "RIGHT", "D": "LEFT"}[a])
                        continue
                    pos = tuple(rcur) if not s else parse_move(s)
                    if pos is None:
                        note = "  형식이 올바르지 않아요. 열(A~O)+행(1~15), 예: H8\n"
                    elif board[pos[1]][pos[0]] != EMPTY:
                        rcur[:] = pos
                        note = "  이미 돌이 있는 자리예요.\n"
                    else:
                        break
            x, y = pos
            board[y][x] = turn
            last = (x, y)
            cur[:] = rcur[:] = [x, y]
            moves += 1
            won = is_win(board, x, y, turn)
            if won or moves == SIZE * SIZE:
                lose, win = "패배했습니다. 다음엔 이길 거예요!", "🎉 승리했습니다!"
                mine = "무승부입니다." if not won else (win if turn == BLACK else lose)
                theirs = "무승부입니다." if not won else (lose if turn == BLACK else win)
                render(board, last, BLACK, names, footer=mine + "\n")
                out(CLEAR + board_text(board, last, WHITE, names) + theirs + "\n")
                return
            turn = WHITE if turn == BLACK else BLACK
    except (KeyboardInterrupt, EOFError):
        out("\n상대가 게임을 나갔습니다.\n")
        print("\n게임을 나갔습니다.")
    finally:
        sock.close()


# ---------------------------------------------------------------- 진입점
def host(name, port):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("", port))
    srv.listen(1)

    stop = threading.Event()
    threading.Thread(target=beacon, args=(name, port, stop), daemon=True).start()
    ip = local_ip()
    print(f"방을 열었습니다 → {ip}:{port}  (방 이름: {name})")
    print("참가 방법을 상대에게 알려 주세요:")
    print("  omok.py가 있으면  : python3 omok.py join")
    print(f"  코드가 없으면 Mac : nc {ip} {port}")
    print(f"  코드가 없으면 Win : curl telnet://{ip}:{port}")
    print("상대가 참가하기를 기다리는 중... (Ctrl+C로 취소)")
    try:
        sock, addr = srv.accept()
    finally:
        stop.set()
        srv.close()

    if not is_omok_client(sock):
        play_vs_nc(sock, name)
        return
    conn = Conn(sock)
    conn.send(type="hello", name=name)
    hello = conn.recv()
    if not hello or hello.get("type") != "hello":
        print("상대와 연결하지 못했습니다.")
        conn.close()
        return
    play(conn, BLACK, {BLACK: name, WHITE: hello.get("name", "상대")})


def join(target, name):
    if target:
        ip, _, p = target.partition(":")
        port = int(p) if p else GAME_PORT
    else:
        print("같은 네트워크에서 열린 방을 찾는 중...")
        rooms = list(discover().items())
        if not rooms:
            print("방을 찾지 못했어요. IP를 직접 입력해 보세요: python omok.py join 192.168.0.10")
            return
        for i, ((ip, port), rname) in enumerate(rooms, 1):
            print(f"  {i}. {rname}  ({ip}:{port})")
        choice = input("참가할 방 번호 > ").strip()
        if not choice.isdigit() or not 1 <= int(choice) <= len(rooms):
            print("취소했습니다.")
            return
        (ip, port), _ = rooms[int(choice) - 1]

    try:
        sock = socket.create_connection((ip, port), timeout=5)
    except OSError as e:
        print(f"{ip}:{port} 에 연결하지 못했습니다: {e}")
        return
    sock.settimeout(None)

    conn = Conn(sock)
    conn.send(type="hello", name=name)
    hello = conn.recv()
    if not hello or hello.get("type") != "hello":
        print("상대와 연결하지 못했습니다.")
        conn.close()
        return
    play(conn, WHITE, {BLACK: hello.get("name", "상대"), WHITE: name})


def main():
    if os.name == "nt":
        os.system("")  # Windows 터미널에서 ANSI 색상/커서 이동 활성화

    try:
        default_name = getpass.getuser()
    except Exception:
        default_name = "플레이어"

    ap = argparse.ArgumentParser(description="LAN 오목")
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("host", help="방 만들기 (흑, 선공)")
    h.add_argument("--name", default=default_name)
    h.add_argument("--port", type=int, default=GAME_PORT)
    j = sub.add_parser("join", help="방 참가하기 (백)")
    j.add_argument("target", nargs="?", help="호스트 IP[:포트] (생략 시 자동 검색)")
    j.add_argument("--name", default=default_name)
    args = ap.parse_args()

    try:
        if args.cmd == "host":
            host(args.name, args.port)
        else:
            join(args.target, args.name)
    except KeyboardInterrupt:
        sys.stdout.write("\033[?25h")
        print("\n종료합니다.")


if __name__ == "__main__":
    main()
