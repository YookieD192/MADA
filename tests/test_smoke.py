def test_application_imports():
    import fastapi
    import streamlit

    import backend
    import frontend

    assert backend is not None
    assert fastapi is not None
    assert frontend is not None
    assert streamlit is not None
