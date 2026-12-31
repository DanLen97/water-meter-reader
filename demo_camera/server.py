"""Standalone synthetic analog water meter; no Reader, model or device dependencies."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import math
import random
import time

from PIL import Image, ImageDraw, ImageFilter, ImageFont

SIZE = (960, 640)
ROLL_START = (206, 232)
ROLL_WIDTH = 64
ROLL_GAP = 5
ROLL_HEIGHT = 96
CAPACITY_M3 = Decimal("100000")
NS_PER_SECOND = 1_000_000_000
# Quantize camera exposure time, not the simulated motion or volume. One cached
# frame per 250 ms prevents a burst of requests forcing unbounded rendering.
FRAME_NS = 250_000_000


@dataclass(frozen=True)
class DemoConfig:
    start_m3: Decimal = Decimal("123.456")
    rate_m3_per_hour: Decimal = Decimal("0.12")
    pointers: int = 0
    glare: bool = False
    blur: bool = False

    def __post_init__(self):
        # Limit precision too: all arithmetic remains small and exact.
        for value, maximum in ((self.start_m3, CAPACITY_M3),
                               (self.rate_m3_per_hour, Decimal("10"))):
            if (not isinstance(value, Decimal) or not value.is_finite()
                    or not 0 <= value <= maximum
                    or not -6 <= value.as_tuple().exponent <= 6):
                raise ValueError("Invalid bounded demo quantity (max six decimal places)")
        if self.start_m3 >= CAPACITY_M3:
            raise ValueError("Starting total must fit the five integer rollers")
        if type(self.pointers) is not int or not 0 <= self.pointers <= 4:
            raise ValueError("Use zero through four pointer dials")
        if type(self.glare) is not bool or type(self.blur) is not bool:
            raise ValueError("Image artifacts must be boolean")


@dataclass(frozen=True)
class RollerPosition:
    digit: int
    phase: float


@lru_cache(maxsize=10)
def font(size: int):
    # Pillow bundles the local default font; no OS font path or downloaded asset.
    return ImageFont.load_default(size=size)


def label(draw, xy, text, size, fill, anchor="mm"):
    draw.text(xy, text, font=font(size), fill=fill, anchor=anchor)


def _pointer(draw, center, radius, value, multiplier):
    x, y = center
    draw.ellipse((x-radius, y-radius, x+radius, y+radius),
                 fill="#f3efe3", outline="#99988c", width=2)
    for n in range(10):
        theta = n * math.tau / 10 - math.pi/2
        a = (x+(radius-7)*math.cos(theta), y+(radius-7)*math.sin(theta))
        b = (x+(radius-13)*math.cos(theta), y+(radius-13)*math.sin(theta))
        draw.line((a, b), fill="#555d60", width=2)
        label(draw, (x+(radius-22)*math.cos(theta),y+(radius-22)*math.sin(theta)),
              str(n), 12, "#42494a")
    theta = value * math.tau / 10 - math.pi/2
    tip = (x+(radius-16)*math.cos(theta),y+(radius-16)*math.sin(theta))
    draw.line(((x,y), tip), fill="#b13d32",width=4)
    draw.ellipse((x-5,y-5,x+5,y+5), fill="#4a5154")
    label(draw,(x,y+radius+13),multiplier,13,"#51585a")


class DemoMeter:
    def __init__(self, config: DemoConfig):
        self.config = config

    def total(self, elapsed_ns: int) -> Decimal:
        if type(elapsed_ns) is not int or elapsed_ns < 0:
            raise ValueError("Elapsed nanoseconds must be nonnegative")
        # Display capacity rollover is mechanical, not accepted-reading policy.
        elapsed_hours = Decimal(elapsed_ns) / Decimal(3600 * NS_PER_SECOND)
        return (self.config.start_m3 + self.config.rate_m3_per_hour*elapsed_hours) % CAPACITY_M3

    def position(self, elapsed_ns: int) -> tuple[RollerPosition, ...]:
        litres = self.total(elapsed_ns) * 1000
        wheels = []
        for exponent in range(7, -1, -1):
            scale = 10 ** exponent
            whole, remainder = divmod(litres, scale)
            # All carrying wheels move during the final litre before their
            # own next rollover. Lower wheel moves continuously; no rounding
            # or independent random digit increments.
            phase = max(Decimal(0), 1 - (scale - remainder))
            wheels.append(RollerPosition(int(whole) % 10, float(phase)))
        return tuple(wheels)

    def snapshot(self, elapsed_ns: int) -> bytes:
        total = self.total(elapsed_ns)
        image = Image.new("RGB", SIZE, "#565f64")
        draw = ImageDraw.Draw(image)
        # A plain, original brass/steel-like face. Not a real product, no
        # external photos, branding or identifying serial numbers.
        draw.rounded_rectangle((63,36,897,604),radius=154,fill="#363d40",outline="#2a3033",width=5)
        draw.rounded_rectangle((83,54,877,586),radius=137,fill="#a9ac9f",outline="#d5d9d4",width=6)
        draw.rounded_rectangle((104,75,856,565),radius=116,fill="#e1dfd4",outline="#666b68",width=4)
        for x,y in ((151,137),(809,137),(151,506),(809,506)):
            draw.ellipse((x-11,y-11,x+11,y+11),fill="#8d918b",outline="#5c625e",width=2)
            draw.line((x-7,y+6,x+7,y-6),fill="#454b48",width=2)
        label(draw,(480,125),"DEMO  WATER METER",28,"#303a3d")
        label(draw,(480,157),"SYNTHETIC CAMERA  |  DN 15",15,"#5a6565")
        label(draw,(480,193),"TOTAL VOLUME",18,"#535a58")
        draw.rounded_rectangle((195,220,765,342),radius=7,fill="#303737",
                               outline="#60645b",width=3)
        for i, wheel in enumerate(self.position(elapsed_ns)):
            x = ROLL_START[0] + i * (ROLL_WIDTH + ROLL_GAP)
            y = ROLL_START[1]
            red = i >= 5
            background = "#923e37" if red else "#eeece2"
            foreground = "#fff4ea" if red else "#272d2c"
            tile=Image.new("RGB",(ROLL_WIDTH,ROLL_HEIGHT),background)
            d=ImageDraw.Draw(tile)
            stride=86
            center=ROLL_HEIGHT/2-wheel.phase*stride
            for offset in (-1,0,1,2):
                label(d,(ROLL_WIDTH/2, center+offset*stride),
                      str((wheel.digit+offset)%10),78,foreground)
            # Wheel curvature / recessed window: darker edges, light center.
            shading=Image.new("RGBA",tile.size,(0,0,0,0))
            sd=ImageDraw.Draw(shading)
            for row in range(ROLL_HEIGHT):
                alpha=round(96*(abs(row-(ROLL_HEIGHT-1)/2)/(ROLL_HEIGHT/2))**3)
                sd.line((0,row,ROLL_WIDTH-1,row),fill=(0,0,0,alpha))
            tile=Image.alpha_composite(tile.convert("RGBA"),shading).convert("RGB")
            image.paste(tile,(x,y))
        # Decimal separation is a fixed face marking, not an extra wheel.
        x = ROLL_START[0]+5*(ROLL_WIDTH+ROLL_GAP)-4
        draw.line((x,224,x,334),fill="#ece3cd",width=2)
        label(draw,(739,363),"m",21,"#323a39")
        label(draw,(752,356),"3",13,"#323a39")
        if self.config.pointers:
            spacing=138
            for i in range(self.config.pointers):
                x=round(480+(i-(self.config.pointers-1)/2)*spacing)
                exponent=-4-i
                value=float((total/(Decimal(10)**exponent))%10)
                _pointer(draw,(x,443),54,value,f"x10^{exponent} m3")
        else:
            label(draw,(480,425),"Q3 2.5 m3/h",20,"#59635f")
            label(draw,(480,466),"LOCAL DEMONSTRATION ONLY",17,"#69716c")
        label(draw,(480,529),"NOT A BILLING METER  |  GENERATED IMAGE",13,"#5f6965")

        # Tiny deterministic camera noise on the non-meter background models
        # independent exposures without encoding a reading or changing digits.
        # Avoid identical bytes on a stationary meter (Reader rejects duplicate
        # JPEG hashes). No data is kept beyond the one cached exposure.
        rng=random.Random(elapsed_ns//FRAME_NS)
        for y in range(8,28):
            for x in range(8,40):
                draw.point((x,y),fill=tuple(max(0,min(255,c+rng.randint(-5,5))) for c in (86,95,100)))
        if self.config.glare:
            overlay=Image.new("RGBA", SIZE,(0,0,0,0))
            ImageDraw.Draw(overlay).polygon([(270,105),(303,105),(580,360),(535,360)],
                                            fill=(255,255,255,120))
            image=Image.alpha_composite(image.convert("RGBA"),overlay.filter(ImageFilter.GaussianBlur(8))).convert("RGB")
        if self.config.blur:
            image=image.filter(ImageFilter.GaussianBlur(1.7))
        out=io.BytesIO()
        image.save(out,"JPEG",quality=88)
        return out.getvalue()


class DemoServer(HTTPServer):
    # One handler at a time; OS queue and socket read/write timeout are bounded.
    request_queue_size=4
    timeout=1

    def __init__(self, address, config, clock_ns):
        self.meter=DemoMeter(config)
        self.clock_ns=clock_ns
        self.origin=clock_ns()
        self.cached_time=None
        self.cached_snapshot=None
        super().__init__(address,SnapshotHandler)

    def get_request(self):
        conn,address=super().get_request()
        conn.settimeout(2)
        return conn,address

    def handle_error(self, request, client_address):
        # The synthetic endpoint is not a request logging service.
        pass

    def jpeg(self):
        elapsed=max(0,self.clock_ns()-self.origin)
        frame_time=elapsed//FRAME_NS*FRAME_NS
        if frame_time!=self.cached_time:
            self.cached_snapshot=self.meter.snapshot(frame_time)
            self.cached_time=frame_time
        return self.cached_snapshot


class SnapshotHandler(BaseHTTPRequestHandler):
    server_version="DemoCamera"
    sys_version=""
    def do_GET(self):
        if self.path!="/snapshot.jpg":
            self.send_error(404)
            return
        raw=self.server.jpeg()
        self.send_response(200)
        self.send_header("Content-Type","image/jpeg")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(raw)))
        self.send_header("X-Content-Type-Options","nosniff")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError,ConnectionResetError,TimeoutError):
            pass

    def log_message(self, *_):
        # Do not log untrusted request paths, IPs, auth headers or queries.
        pass


def create_server(config: DemoConfig, *, bind="127.0.0.1",port=8081,clock_ns=time.monotonic_ns):
    if bind not in ("127.0.0.1","0.0.0.0"):
        raise ValueError("Use loopback; all interfaces are explicit container-only opt-in")
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("Invalid port")
    return DemoServer((bind,port),config,clock_ns)


def quantity(text):
    if len(text)>24 or any(ch not in "0123456789." for ch in text):
        raise argparse.ArgumentTypeError("Use a bounded nonnegative decimal")
    try:
        return Decimal(text)
    except ArithmeticError:
        raise argparse.ArgumentTypeError("Invalid decimal") from None


def boolean(text):
    if text.lower() == "true":
        return True
    if text.lower() == "false":
        return False
    raise argparse.ArgumentTypeError("Use true or false")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind",choices=("127.0.0.1","0.0.0.0"),default="127.0.0.1")
    parser.add_argument("--port",type=int,default=8081)
    parser.add_argument("--start-m3",type=quantity,default=Decimal("123.456"))
    parser.add_argument("--rate-m3-per-hour",type=quantity,default=Decimal("0.12"))
    parser.add_argument("--pointers",type=int,choices=range(5),default=0)
    parser.add_argument("--glare",type=boolean,nargs="?",const=True,default=False)
    parser.add_argument("--blur",type=boolean,nargs="?",const=True,default=False)
    args=parser.parse_args()
    try:
        config=DemoConfig(args.start_m3,args.rate_m3_per_hour,args.pointers,args.glare,args.blur)
        server=create_server(config,bind=args.bind,port=args.port)
    except (ValueError,OSError) as exc:
        parser.error(str(exc))
    with server:
        print(f"Synthetic snapshot endpoint: http://{args.bind}:{server.server_port}/snapshot.jpg",flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__=="__main__":
    main()
