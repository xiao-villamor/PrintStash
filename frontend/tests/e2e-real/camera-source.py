"""Private LAN camera fixture for the real browser suite."""
import base64
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AUTH = "Basic " + base64.b64encode(b"camera:camera-test-password").decode()
OFFLINE = set()
IMAGES = {
    "bed": base64.b64decode(
        "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAsICAoIBwsKCQoNDAsNERwSEQ8PESIZGhQcKSQrKigkJyctMkA3LTA9MCcnOEw5PUNF"
        "SElIKzZPVU5GVEBHSEX/2wBDAQwNDREPESESEiFFLicuRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVF"
        "RUVFRUVFRUX/wAARCABsAMADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUF"
        "BAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVW"
        "V1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi"
        "4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAEC"
        "AxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVm"
        "Z2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq"
        "8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDmKKKK5j6oKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAo"
        "oooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooA"
        "KKKKACiiigAooooAKKKKACiiigAq/pemHUhe4l8s2ts1xjbnftIG3rx161QrpfBfn/atU+yZ+0f2dL5eOu7cuMe+aa3M6snGDaMK"
        "4sLu0RWubWeFX+6ZIyoP0zSx6feS27XEdpO8C9ZVjJUfj0rc0s3Q0bW/7R837KYePOz/AK/cNuM9+tbd28cfiW0Fla6jIFWI2piu"
        "FWEptHbYcL1zz607GUqzTtY4SC2mupRFbQyTSHokalj+Qq9Po0tro326ffFJ9pNuYHjKkfIGzz9emK19zN4d1WTS08uVtQ/fLCcl"
        "YMHaMj+HdSah9s/4QKz+2+Zu+2ny/MznZs46++aVhuq21bvY5aiiikdAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABU"
        "sNxNbljBNJEXXYxRiu5fQ47cVFRQG5Yub+7vAourqacL93zZC2PpmlTULyO2Nsl3OsB6xCQhT+HSq1FAuVbWJre6ntJPMtp5IZMY"
        "3RuVP5ilmvbq4QpPczSqX3lXkJBbGM898cZqCigLK9wooooGFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFF"
        "ABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRR"
        "RQAUUUUAFFFFABRRRQB//9k="
    ),
    "nozzle": base64.b64decode(
        "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAsICAoIBwsKCQoNDAsNERwSEQ8PESIZGhQcKSQrKigkJyctMkA3LTA9MCcnOEw5PUNF"
        "SElIKzZPVU5GVEBHSEX/2wBDAQwNDREPESESEiFFLicuRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVF"
        "RUVFRUVFRUX/wAARCABsAMADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUF"
        "BAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVW"
        "V1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi"
        "4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAEC"
        "AxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVm"
        "Z2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq"
        "8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDEooorE8QKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAoo"
        "ooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAK"
        "KKKACiiigAooooAKKKKACiiigAqSKCWff5MTybF3NsUnavqfao63vCsz28mqzRnDpp8jKfQ5XBoKiruxkXFldWoU3NtNCG+6ZEK5"
        "+maWLT7yeEzQ2k8kQ6ukZKj8cVrWUslx4V1kTO0gjkgddxzglmBNWtc/tD+3rf8AszzvI2R/YvKzt27R0x75zTsXyK1znba0uLyQ"
        "x2sEs7gbisSFiB64FPm029t5Io57O4ieU7Y1eJgXPoARz1H51v3mmLqXi6/FrIIbSJt9xMnRBgbvx3ZwKz9QnuNZ1OC2s4JEiT91"
        "aw9wPU+56k0WE4WRSn0rULaJpbixuYol6vJCygdupFP1bTTpmrTWCyGYxsFDBcbsgHpz61o61L9gtRpFqzOiENdT84lk9B/sjt71"
        "syBB471UurmX7OxgCHDl9i/dJB5xuxRYr2a29P1OOuLK5tNv2m2mh3fd8xCufpmoK6SeVf8AhHb1VtbtYmlTD3c4ba+f4RtHOM5r"
        "m6RnKKWwUUUUEhRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABT45pYd/lSOnmKUfaxG5T1B9R7UyigB6zSpFJEkjrHJjegYgNjpkd8V"
        "NFqF5BCYYbueOI9USQhT+GarUUBdli2vruy3fZLqaDfjd5UhXdjpnH1NPfVdQkljle+uWlizsczMSmeDg54zVSigd2W59V1C5iaK"
        "4vrmWJuqSTMwPfoTUUt3czyJJLcSySIAEZ3JKgdAD2qGigLtk1xeXN2VNzcSzFeAZHLY/OoaKKBbhRRRQAUUUUAFFFFABRRRQAUU"
        "UUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAF"
        "FFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQB//2Q=="
    ),
    "second": base64.b64decode(
        "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAsICAoIBwsKCQoNDAsNERwSEQ8PESIZGhQcKSQrKigkJyctMkA3LTA9MCcnOEw5PUNF"
        "SElIKzZPVU5GVEBHSEX/2wBDAQwNDREPESESEiFFLicuRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVFRUVF"
        "RUVFRUVFRUX/wAARCABsAMADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUF"
        "BAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVW"
        "V1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi"
        "4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAEC"
        "AxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVm"
        "Z2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq"
        "8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDmqKKK+lPNCiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAK"
        "KKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKA"
        "CiiigAooooAKKKKACiiigAooooAKfFDJPKscMbySN0RFJJ/AUytrwzLNDd3Tw2rXKfZnWZY3CuqHGWX3FTN8sWxpXZkz281rKYri"
        "GSGQdUkUqR+BqSewvLaJZbi1nijb7rvGVB+hNdbbQRjW/D0s9xJNZSBxAl0gWSMjOAx7jdjBqBZsWusbrPUeYWWc3tyCisSNpxsG"
        "Wz0/GsfbPov6vYvkOZt7C7u0Z7a1nmVPvNHGWA+uKZBbT3MvlW8Mksn9yNSx/IV0Wqreiz0IaX532c2ylPIzjzsnf0/izip7k3ra"
        "JqxUKNR+2r9s+zYz5e327bs596ftWLlOXksrmK5W3ktpknYgLEyEMSegA6099NvY4WmezuFiQkM5iYKCOOTiuo0/zf7P8P8A2/d9"
        "p/tVPs/mfe8nK569t2KNNvJ7rx9cRzSu0Uj3ETRk/KUCvhcenApOq9dNh8iOUtrO5vGK2tvLOwGSIkLEflVq/wBJew06wuZHbfd+"
        "ZmJk2mMo23Hv+lac3njwdpx0/fsM0v2rys535Gzdj/Z6VJ4n+1f2HoH27d9o8qXdv+9jcMZ98Yp+0bkl5v8AC4uVWZzFFFFbkBRR"
        "RQAUUUUAFFFFABRRRQAUUUUAFFFFABT4ZpbeVZIZHjkXo6MQR+IplFICW4up7qXzbmeSaTpvkcsfzNPnv7u6jWO4up5kT7qySFgP"
        "oDVeiiyC5Yg1C8tY2jt7ueFG+8schUH6gUyC5ntZfNt5pIZP78bFT+YqKiiyC5PJe3UtytxJczPOpBWVnJYEdCD1pqXU8VwbiOeR"
        "JySfNVyGyevPXnJqKiiyC5PbXt1Zlja3M0BbgmJyufypst1PcKizTySKmSodyQuTk4z0yeaioosr3C4UUUUwCiiigAooooAKKKKA"
        "CiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiii"
        "gAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKAP//Z"
    ),
}


class CameraHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        image = self.path.rsplit("/", 1)[-1]
        if self.path == "/health":
            self.send_response(204)
            self.end_headers()
        elif self.path.startswith("/offline/") and image in IMAGES:
            OFFLINE.add(image)
            self.send_response(204)
            self.end_headers()
        elif image not in IMAGES or image in OFFLINE:
            self.send_error(503)
        elif self.headers.get("Authorization") != AUTH and self.path != "/stream/second":
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="camera"')
            self.end_headers()
        elif self.path.startswith("/stream/"):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=camera")
            self.end_headers()
            frame = IMAGES[image]
            header = f"--camera\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n"
            try:
                while image not in OFFLINE:
                    self.wfile.write(header.encode() + frame + b"\r\n")
                    time.sleep(0.2)
            except (BrokenPipeError, ConnectionResetError):
                return
        else:
            data = IMAGES[image]
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)


ThreadingHTTPServer(("0.0.0.0", 8090), CameraHandler).serve_forever()
