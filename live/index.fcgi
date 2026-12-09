#!/usr/bin/python3
"""CGI-Adapter fuer Mieterverwaltung Demo auf KAS Shared Hosting."""
import os
import sys
from pathlib import Path

HERE = Path(__file__).parent.resolve()
sys.path.insert(0, str(HERE / 'vendor'))
sys.path.insert(0, str(HERE))

# Saubere URLs: SCRIPT_NAME bereinigen
script_name = os.environ.get('SCRIPT_NAME', '')
if script_name.endswith('/index.fcgi'):
    os.environ['SCRIPT_NAME'] = script_name[:-len('/index.fcgi')]

import db
db.init()
from app import app
from wsgiref.handlers import CGIHandler
CGIHandler().run(app)
