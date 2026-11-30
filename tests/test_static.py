"""Atom's static/ and the project's static_extend/ are served together at /static."""
import os
import shutil
import tempfile
import unittest

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from function import func_api_error
from function import func_app_page_response
from function import func_app_static_add
from function import func_app_static_page_list
from function import func_app_static_page_path
from router import index


class StaticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        previous = os.getcwd()
        os.chdir(self.temp.name)    # the page route reads ./static and ./static_extend, as Atom runs from the project root
        self.addCleanup(os.chdir, previous)
        self.atom, self.project = os.path.join(self.temp.name, "static"), os.path.join(self.temp.name, "static_extend")
        os.makedirs(self.atom)
        self.write(self.atom, "api.html", "atom page")

    def write(self, directory, name, content):
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, name), "w") as file: file.write(content)

    def client(self):
        """Atom's static mount and its real page route (router/index.py), with the app_state it reads."""
        app = FastAPI()
        func_app_static_add(app=app, directories=(self.atom, self.project))
        app.include_router(index.router)
        app.state.func_app_static_page_path, app.state.func_app_page_response, app.state.func_api_error = func_app_static_page_path, func_app_page_response, func_api_error
        app.state.cache_static_version, app.state.config_page_csp, app.state.config_is_page_csp_report_only = {}, None, True
        app.add_exception_handler(Exception, lambda request, error: JSONResponse({"status": 0}, status_code=getattr(error, "status_code", 500)))    # Atom's middleware does this in the app
        return TestClient(app, raise_server_exceptions=False)

    def test_both_folders_are_served_at_static(self):
        self.write(self.project, "notes.html", "project page")
        client = self.client()
        self.assertEqual(client.get("/static/api.html").text, "atom page")
        self.assertEqual(client.get("/static/notes.html").text, "project page")
        self.assertEqual(client.get("/static/missing.html").status_code, 404)

    def test_static_files_revalidate_every_load(self):
        client = self.client()
        first = client.get("/static/api.html")
        self.assertEqual(first.headers["cache-control"], "no-cache")
        self.assertEqual(client.get("/static/api.html", headers={"if-none-match": first.headers["etag"]}).status_code, 304)

    def test_missing_static_extend_is_fine(self):
        self.assertEqual(self.client().get("/static/api.html").text, "atom page")

    def test_same_file_in_both_folders_stops_startup(self):
        self.write(self.project, "api.html", "project copy")
        with self.assertRaisesRegex(Exception, "api.html clashes with"):
            self.client()

    def test_os_files_in_both_folders_are_ignored(self):
        for name in (".DS_Store", "Thumbs.db", "desktop.ini"):
            self.write(self.atom, name, "os")
            self.write(self.project, name, "os")
        self.assertEqual(self.client().get("/page/api").status_code, 200)

    def test_names_clash_ignoring_case(self):
        for atom_name, project_name, error in (("logo.png", "Logo.png", "Logo.png clashes with"), ("report.html", "REPORT/index.html", "both are /page/report")):
            with self.subTest(name=project_name):
                self.write(self.atom, atom_name, "")
                self.write(os.path.join(self.project, os.path.dirname(project_name)), os.path.basename(project_name), "")
                with self.assertRaisesRegex(Exception, error): self.client()
                os.remove(os.path.join(self.atom, atom_name)); os.remove(os.path.join(self.project, project_name))

    def test_two_pages_with_one_name_stop_startup(self):
        for folder in (self.atom, self.project):
            with self.subTest(folder=folder):
                self.write(os.path.join(folder, "api"), "index.html", "folder page")    # static/api.html already exists
                with self.assertRaisesRegex(Exception, "both are /page/api"):
                    self.client()
                shutil.rmtree(os.path.join(folder, "api"))

    def test_page_list_has_html_files_and_folders_with_index_html_only(self):
        self.write(self.atom, "home.html", "")
        self.write(self.atom, "data.csv", "a,b")
        self.write(os.path.join(self.atom, "report"), "index.html", "")
        self.write(os.path.join(self.atom, "assets"), "app.js", "")    # a folder without index.html is not an app
        self.write(self.project, "NOTES.html", "")
        self.write(os.path.join(self.project, "_files"), "index.html", "")    # any name is a page: _, . and uppercase too
        self.write(self.project, ".draft.html", "")
        pages = func_app_static_page_list(directories=(self.atom, self.project))
        self.assertEqual([{key: value for key, value in page.items() if key != "path"} for page in pages], [
            {"name": ".draft", "url": "/page/.draft", "folder": "static_extend"},
            {"name": "Api", "url": "/page/api", "folder": "static"},
            {"name": "Home", "url": "/page/home", "folder": "static"},    # every page is listed, the home page too
            {"name": "Notes", "url": "/page/NOTES", "folder": "static_extend"},    # the URL keeps the file's name; the label is capitalized the same way for every app
            {"name": "Report", "url": "/page/report", "folder": "static"},
            {"name": "_files", "url": "/page/_files", "folder": "static_extend"},
        ])
        self.assertEqual([page["path"] for page in pages], [os.path.join(self.project, ".draft.html"), os.path.join(self.atom, "api.html"), os.path.join(self.atom, "home.html"), os.path.join(self.project, "NOTES.html"), os.path.join(self.atom, "report", "index.html"), os.path.join(self.project, "_files", "index.html")])

    def test_page_list_without_folders_is_empty(self):
        self.assertEqual(func_app_static_page_list(directories=(os.path.join(self.temp.name, "none"),)), [])

    def test_every_listed_page_is_served(self):
        self.write(os.path.join(self.project, "report"), "index.html", "")
        client = self.client()
        for page in func_app_static_page_list(directories=(self.atom, self.project)):
            with self.subTest(page=page["url"]): self.assertEqual(client.get(page["url"]).status_code, 200)

    def test_page_by_name_serves_the_file_or_the_folder_index(self):
        self.write(os.path.join(self.project, "cdd"), "index.html", "cdd app")
        client = self.client()
        self.assertEqual(client.get("/page/api").text, "atom page")
        self.assertEqual(client.get("/page/cdd").text, "cdd app")
        self.assertEqual(client.get("/page/cdd?tab=overview").text, "cdd app")    # the query is the page's own; the server ignores it
        for name in ("missing", "API", "cdd/overview", ".env", "cdd.html"):    # ".." never reaches the route (the client resolves it to /); func_app_static_page_path refuses it below
            with self.subTest(name=name): self.assertEqual(client.get(f"/page/{name}").status_code, 404)

    def test_any_name_is_a_page(self):
        self.write(os.path.join(self.project, "_files"), "index.html", "underscore folder")
        self.write(self.project, "My Report.html", "spaced file")
        client = self.client()
        self.assertEqual(client.get("/page/_files").text, "underscore folder")
        self.assertEqual(client.get("/page/My%20Report").text, "spaced file")
        self.assertEqual(client.get("/page/my report").status_code, 404)    # names match exactly

    def test_page_path_rejects_unsafe_names(self):
        for name in ("", "../static/api", "api.html", "a/b", "Api", None):
            with self.subTest(name=name): self.assertIsNone(func_app_static_page_path(name=name, directories=(self.atom, self.project)))


class PageIndependenceTests(unittest.TestCase):
    def test_no_page_links_to_another(self):
        """Each page in static/ stands alone: it never links or points to another page."""
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
        import re
        for name in sorted(os.listdir(root)):
            if not name.endswith(".html"): continue
            with open(os.path.join(root, name)) as file: text = file.read()
            with self.subTest(page=name): self.assertEqual(sorted(set(re.findall(r"/page/(\w+)", text)) - {name[:-5]}), [])
