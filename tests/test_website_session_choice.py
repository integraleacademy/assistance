from datetime import date, datetime

import crm_public_sessions as website


def public_row(slug, identifier, city, start, end, exam, **extra):
    return {"id": identifier, "training": {"slug": slug}, "location": city,
            "startDate": start, "endDate": end, "examDate": exam, **extra}


def test_only_the_available_session_at_the_selected_centre_is_transferred(monkeypatch):
    start, end = date(2027, 1, 4), date(2027, 2, 18)
    rows = [public_row("desp-dssp", identifier, city, str(start), str(end), "2027-02-19")
            for identifier, city in (("idf", "Paris"), ("var", "Puget-sur-Argens"))]
    monkeypatch.setattr(website, "_published_sessions", lambda **_: website._public_calendar(rows))
    form = {centre: {"DESP_INIT": [{"label": "Période publiée", "date_examen": "2027-02-19", "catalogue_id": centre}]}
            for centre in ("paris", "cote_azur")}
    def select(identifier, code="DESP_INIT"):
        return website.website_course_selection(identifier, code, form, datetime(2026, 12, 5), lambda _: (start, end))
    assert select("idf")["catalogue_id"] == "paris"
    assert select("var")["centre"] == "cote_azur"
    assert select("idf", "APS") is None
    assert select("missing") is None
    form["paris"]["DESP_INIT"][0]["badge"] = "Complet"
    assert select("idf") is None
    form["paris"]["DESP_INIT"][0]["full"] = True
    assert select("idf") is None
    form["cote_azur"]["DESP_INIT"] *= 2
    assert select("var") is None


def test_vtc_keeps_two_exams_distinct_and_checks_the_noon_deadline(monkeypatch):
    rows = [public_row("vtc", key, "Puget-sur-Argens", deadline, theory, practical, scheduleKind="vtc-exam")
            for key, deadline, theory, practical in (("jan", "2027-01-08", "2027-01-26", "2027-02-22"),
                                                      ("mar", "2027-03-05", "2027-03-30", "2027-04-26"))]
    monkeypatch.setattr(website, "_published_sessions", lambda **_: website._public_calendar(rows))
    def select(key, hour):
        return website.website_course_selection(key, "VTC", {}, datetime(2027, 1, 8, hour), None)
    january, march = select("jan", 11), select("mar", 11)
    assert "26 janvier 2027" in january["label"] and "22 février 2027" in january["label"]
    assert january["date_examen"] == "2027-01-26"
    assert march["date_examen"] == "2027-03-30" and march["label"] != january["label"]
    assert select("jan", 12) is None
    assert select("mar", 12)["centre"] == "cote_azur"
    assert website.desk_calendar({}, today=date(2026, 12, 5), date_range=None, use_public=True) == {}


def test_unconfirmed_cached_calendar_cannot_prefill_an_application(monkeypatch):
    monkeypatch.setattr(website, "_next_refresh", float("inf"))
    monkeypatch.setattr(website, "_refresh_ok", False)
    monkeypatch.setattr(website, "_calendar", {("cote_azur", "VTC_EXAM"): ["previous"]})
    assert website._published_sessions()
    assert website._published_sessions(require_current=True) == {}
