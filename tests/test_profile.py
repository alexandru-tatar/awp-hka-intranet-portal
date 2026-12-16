"""Mein Profil: Menü oben rechts, RZ-Kürzel, Profilbild; dazu „Neue App“ auf der Startseite."""

import io
import re

import pytest
from PIL import Image

from conftest import login
from fakes.fake_gitlab import FakeGitLab
from portal.service.people_service import PAGE_SIZE
from portal.service.person_names import account_name, initials
from portal.service.profile_service import MAX_UPLOAD_BYTES
from test_app_creation import PAGE as NEW_APP
from test_app_creation import Setup
from test_people import LIST, PERSON, make_client, shown, visit

PROFILE = "/_portal/profil"
UPLOAD = PROFILE + "/bild"
HKA_SUB = "f:b8d6dbcd-a4e2-4fb7-8a00-5f1412c76dfb:muma1011"


def picture(size=(600, 300), color="red", fmt="PNG", **options) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, fmt, **options)
    return out.getvalue()


def csrf_of(client) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', client.get(PROFILE).text).group(1)


def upload(client, data: bytes, csrf: str | None = None):
    return client.post(UPLOAD, data={"csrf": csrf_of(client) if csrf is None else csrf},
                       files={"bild": ("bild.png", data, "image/png")})


def avatar_of(html: str) -> str | None:
    match = re.search(r'<img src="(/_portal/profil/bild/[^"]+)"', html)
    return match.group(1) if match else None


@pytest.fixture
def person(env):
    return visit(make_client(env), "max")


@pytest.mark.parametrize(("sub", "account"), [
    (HKA_SUB, "muma1011"), ("dev:max", "max"), ("88e2b1", None), ("f:kaputt", None), ("f:b8:", None)])
def test_account_name_comes_from_the_subject(sub, account):
    assert account_name(sub) == account


def test_initials_without_title():
    assert [initials(n) for n in ("Prof. Dr.-Ing. Rainer Neumann", "Max", "", "42")] == ["RN", "M", "", "4"]


def test_menu_holds_profile_and_logout(person):
    header = person.get("/").text.split('<header class="site-header">', 1)[1].split("</header>", 1)[0]
    menu = header.split('<details class="user-menu">', 1)[1].split("</details>", 1)[0]
    assert f'href="{PROFILE}"' in menu and 'data-dialog-open="logout-dialog"' in menu and "</span>max</span>" in menu
    assert header.count('data-dialog-open="logout-dialog"') == 1 and 'aria-hidden="true">MB</span>' in menu


def test_new_app_is_on_the_home_page_not_in_the_header(env):
    client = login(Setup(env, FakeGitLab()).client, "ersteller")
    html = client.get("/").text
    header, rest = html.split("</header>", 1)
    assert NEW_APP not in header and f'href="{NEW_APP}"' in rest
    assert NEW_APP not in login(client, "max").get("/").text


def test_profile_shows_name_account_and_roles(person):
    html = person.get(PROFILE).text
    assert "Max Beispiel" in html and '<span class="mono">max</span>' in html and "Beschäftigte" in html


def test_profile_needs_a_login(env):
    assert make_client(env).get(PROFILE).status_code == 302


def test_picture_is_cropped_shown_and_removed(env, person):
    assert avatar_of(person.get("/").text) is None
    r = upload(person, picture())
    assert r.status_code == 303 and "Ihr Profilbild wurde gespeichert" in person.get(r.headers["location"]).text
    url = avatar_of(person.get("/").text)
    got = person.get(url)
    assert got.headers["content-type"] == "image/webp" and got.headers["cache-control"].startswith("private")
    assert Image.open(io.BytesIO(got.content)).size == (256, 256)
    upload(person, picture(color="blue"))
    assert avatar_of(person.get("/").text) != url                         # neue Adresse, kein altes Bild aus dem Cache
    assert [p.suffix for p in (env / "docs" / "avatars").iterdir()] == [".webp"]
    person.post(UPLOAD + "/entfernen", data={"csrf": csrf_of(person)})
    assert avatar_of(person.get("/").text) is None and person.get(url).status_code == 404


def test_phone_photo_is_turned_upright_and_loses_its_metadata(person):
    image = Image.new("RGB", (400, 400), "blue")
    image.paste("red", (0, 0, 200, 400))                                  # links rot
    exif = Image.Exif()
    exif[0x0112] = 6                                                      # Kamera gedreht: links wird oben
    exif[0x010E] = "geheimer Ort"
    out = io.BytesIO()
    image.save(out, "JPEG", exif=exif)
    upload(person, out.getvalue())
    data = person.get(avatar_of(person.get("/").text)).content
    saved = Image.open(io.BytesIO(data)).convert("RGB")
    assert saved.getpixel((128, 30))[0] > 200 and saved.getpixel((128, 226))[2] > 200
    assert b"geheimer Ort" in out.getvalue() and b"geheimer Ort" not in data and not saved.getexif()


@pytest.mark.parametrize(("data", "text"), [
    (b"", "wählen Sie zuerst ein Bild"), (b"<svg onload=alert(1)>", "nicht als Bild öffnen"),
    (picture()[:60], "nicht als Bild öffnen"), (picture(fmt="GIF"), "nicht als Bild öffnen"),
    (b"x" * (MAX_UPLOAD_BYTES + 20_000), "zu groß"),
    (picture(size=(9000, 6000)), "zu groß")], ids=["leer", "svg", "abgeschnitten", "gif", "datei", "pixel"])
def test_bad_files_are_refused(person, data, text):
    r = upload(person, data)
    assert r.status_code == 422 and text in r.text
    assert avatar_of(person.get("/").text) is None


def test_upload_and_remove_need_the_csrf_token(person):
    assert upload(person, picture(), csrf="falsch").status_code in (400, 403)
    assert person.post(UPLOAD + "/entfernen", data={"csrf": "falsch"}).status_code in (400, 403)
    assert avatar_of(person.get("/").text) is None


def test_only_the_person_and_admins_see_a_picture(env, person):
    upload(person, picture())
    url = avatar_of(person.get("/").text)
    assert visit(person, "alexandru").get(url).status_code == 404
    assert visit(person, "admin").get(url).status_code == 200
    assert avatar_of(person.get(LIST).text) == url == avatar_of(person.get(f"{PERSON}?sub=dev:max").text)
    assert person.get(UPLOAD + "/..%2F..%2Fpeople.json").status_code == 404
    csrf = csrf_of(person)
    person.post(PERSON + "/remove", data={"csrf": csrf, "sub": "dev:max"})
    assert list((env / "docs" / "avatars").iterdir()) == []


def test_without_storage_there_are_only_initials(env):
    client = login(make_client(env, docs=False), "max")
    assert "keinen Speicherordner" in client.get(PROFILE).text
    assert client.post(UPLOAD, data={"csrf": re.search(r'name="csrf" value="([^"]+)"', client.get("/").text).group(1)},
                       files={"bild": ("b.png", picture(), "image/png")}).status_code == 404


def test_people_list_shows_and_finds_the_account_name(env):
    admin = visit(make_client(env), "admin")
    store = admin.app.state.portal.doc_service.repo
    store.touch_person(HKA_SUB, "Max Muster", ("student",))
    store.touch_person("88e2b1", "Lara Lokal", ())
    assert "</span>muma1011</span>" in admin.get(LIST).text
    assert shown(admin, "?q=MUMA") == ["Max Muster"] == shown(admin, f"?q={HKA_SUB}")
    assert shown(admin, "?q=b8d6") == []                                 # Nummer der LDAP-Anbindung trifft nicht alle
    assert "muma1011" in admin.get(f"{PERSON}?sub={HKA_SUB}").text


def test_people_list_has_page_numbers(env):
    admin = visit(make_client(env), "admin")
    assert PAGE_SIZE == 10 and 'class="pager"' not in admin.get(LIST).text
    store = admin.app.state.portal.doc_service.repo
    for number in range(95):
        store.touch_person(f"s-{number}", f"Student {number:03}", ("student",))
    html = admin.get(LIST + "?seite=5&q=student").text
    assert "41 bis 50 von 95 Personen" in html
    pager = html.split('class="pager__list"', 1)[1].split("</ul>", 1)[0]
    assert re.findall(r"</span>(\d+)</a>|(…)", pager) == [("1", ""), ("", "…"), ("4", ""), ("5", ""), ("6", ""), ("", "…"), ("10", "")]
    assert "q=student&amp;seite=6" in pager and pager.count('aria-current="page"') == 1
    assert "91 bis 95 von 95 Personen" in admin.get(LIST + "?seite=10&q=student").text
