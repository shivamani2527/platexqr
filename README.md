# platexqr
This is the new project, in which the title says the platexqr, which has two modes person mode and provider mode specifically designed for providing to children.
Project Title

PlateVision — Automated Meal Portion, Menu Compliance & QR Distribution System

Problem Statement

In large-scale nutrition and meal distribution programs (such as Feeding India), coordinators manually submit post-meal feedback on food quantity, menu adherence, and delivery timeliness. Manual reporting is subjective, hard to audit across districts, and makes it difficult to guarantee that every registered beneficiary received their meal without missed servings or duplicates.

Solution Overview

PlateVision provides a dual-mode web application connected to Firebase Realtime Database (https://feedind1-default-rtdb.firebaseio.com/) that automates both meal distribution accountability and nutritional portion auditing:

Mode 1 — The Person (Beneficiary Mode)

Signed Daily QR Meal Pass: Generates an offline, tamper-evident QR code (PlateQR on HTML5 <canvas>) with beneficiary ID, center ID, date, and SHA-256/HMAC signature.
Real-Time Meal Status: Displays ELIGIBLE · NOT YET SERVED before eating and switches to SERVED TODAY ✓ once scanned.
Daily Prescribed Menu & History: Shows today's scheduled Monday–Saturday nutrition chart (food groups, grams, kcal, protein) and personal verified meal history.
Program Registration: Browse active/upcoming meal programs/events, view duration and capacity, and enroll with one click (preventing duplicate registrations).

Mode 2 — The Provider (School Coordinator / NGO Auditor Mode)

QR Meal Distribution & Live Roster: Scan beneficiary QR passes via webcam (BarcodeDetector), QR image upload, manual code/JSON entry, or one-click roster verification. Blocks duplicate claims (409 Conflict / alert) and tracks Pending vs Served headcounts so nobody is missed.
PlateVision CV Portion Auditor: Upload or test thali photos (PlateVisionCV in browser / analyze_thali in Python). Calibrates against standard 30.0 cm steel plate geometry, segments food compartments in HSV color space using connected-component clustering, estimates gram weights, draws bounding boxes + plate rim overlays, cross-checks against the Monday–Saturday nutrition plan, and flags MISSING_ITEM, UNDER_PORTION, and TIMELINESS_BREACH deviations.
Monday–Saturday Menu Plan Manager: View and edit target/minimum grams and nutrition values for each day (Monday–Saturday).
Vendor SLA Scorecard & Analytics: Calculates vendor SLA scores (Grade A–D) from delivery timeliness, portion compliance, menu adherence, and recurring quality anomalies, rendered with interactive Canvas charts.
Meal Programs & Registration Logs: Create feeding programs/events with start/end dates (auto-calculated duration in days), daily serving windows, capacity limits, open/close toggles, and filterable participant registration logs.
Tech Stack & Architecture
Standalone Web App: Single-file HTML5 / CSS3 / Vanilla ES6+ JavaScript (platevision.html, 137,646 bytes) with built-in QR matrix generator, Canvas charts, and in-browser CV pixel pipeline (PlateVision-WebCV).
Python Backend (Optional / Local Server): Zero-dependency Python 3.14 HTTP REST API + SQLite (platevision_app.py and modular backend/), with automatic hooks for opencv-python and ultralytics (YOLOv8) when installed.
Database & Authentication:
Firebase Realtime Database: https://feedind1-default-rtdb.firebaseio.com/ (syncs platevision/users, platevision/centers, platevision/vendors, platevision/menu_plans, platevision/meal_claims/{date}/{uid}, platevision/plate_audits, platevision/programs, and platevision/program_registrations/{program_id}/{uid}).
Auth: Role-based authentication (person / provider), SHA-256 / PBKDF2-HMAC-SHA256 password hashing, HS256 signed session tokens, and optional Firebase Identity Toolkit Auth (apiKey).
Offline / Local Fallback: Browser localStorage (in platevision.html) and SQLite (in platevision_app.py).
