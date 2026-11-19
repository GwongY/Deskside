"""Five simulated student personas and realistic inbox traffic generators for evaluation."""
from __future__ import annotations

from typing import Any

PERSONAS = {
    "bosco": {
        "name": "Bosco Leung",
        "institution": "PolyU",
        "programme": "BSc in Radiography",
        "year": "3",
        "interests": "AI, medical imaging, hackathons, robotics",
        "workload_profile": "Heavy lab reports, clinical placements, technical competitions",
    },
    "emily": {
        "name": "Emily Chen",
        "institution": "HKUST",
        "programme": "BEng in Computer Science",
        "year": "2",
        "interests": "Machine learning, open source, competitive programming",
        "workload_profile": "Coding assignments, algorithm quizzes, GitHub project milestones",
    },
    "kevin": {
        "name": "Kevin Wong",
        "institution": "CUHK",
        "programme": "BBA in Marketing",
        "year": "1",
        "interests": "Business case competitions, fintech, brand strategy",
        "workload_profile": "Group presentation decks, consulting cases, networking events",
    },
    "wing": {
        "name": "Wing Lam",
        "institution": "PolyU",
        "programme": "BSc in Nursing",
        "year": "4",
        "interests": "Community healthcare, pediatric nursing, licensing exams",
        "workload_profile": "Clinical duty rotas, case reflection essays, licensing mock tests",
    },
    "alex": {
        "name": "Alex Tse",
        "institution": "PolyU",
        "programme": "BA in Design (Interaction)",
        "year": "2",
        "interests": "UI/UX, digital fabrication, creative media contests",
        "workload_profile": "Studio crits, physical prototype hand-ins, design portfolio revs",
    },
}


def get_personas() -> dict[str, dict[str, Any]]:
    return dict(PERSONAS)


def generate_persona_traffic(persona_key: str) -> list[dict[str, Any]]:
    """Generate realistic 2-week inbox and LMS traffic for a persona."""
    p = PERSONAS.get(persona_key, PERSONAS["bosco"])

    base_promos = [
        {"title": "Exclusive Bank Credit Card Dining Offers", "body": "Up to 20% discount on campus dining. Unsubscribe.", "sender": "promo@bank.hk", "is_promo": True},
        {"title": "Flash Sale: Laptops and Tech Accessories", "body": "Student discount coupon code SAVE20. Click to opt out.", "sender": "sales@techoutlet.hk", "is_promo": True},
        {"title": "Student Union Pizza Party Voucher", "body": "Buy 1 get 1 free pizza with student ID. Direct marketing.", "sender": "su@union.hk", "is_promo": True},
        {"title": "Gym Membership Student Discount Special", "body": "Zero joining fee and 30% off monthly pass. Opt-out.", "sender": "fitness@campus.hk", "is_promo": True},
        {"title": "Campus Bookstore Clearance Sale", "body": "All notebooks and stationery 40% off. Marketing flyer.", "sender": "books@campus.hk", "is_promo": True},
    ]

    academic_streams = {
        "bosco": [
            {"title": "Lab Report 2: Anatomy Sectioning", "body": "Please submit Lab Report 2 on Blackboard before 27 Nov 2026 23:59. Weight 20%.", "due": "2026-11-27T23:59", "is_promo": False},
            {"title": "Radiation Physics Quiz 3 Closing Notice", "body": "Quiz 3 closes on 1 Dec 2026 at 23:59. 30 multiple choice questions.", "due": "2026-12-01T23:59", "is_promo": False},
            {"title": "Hong Kong AI Agents Challenge 2026/27", "body": "Cyberport invites student teams. Cash prize HKD 50,000. Deadline 3 Jan 2027.", "due": "2027-01-03", "is_promo": False},
            {"title": "Hospital Clinical Placement Orientation", "body": "Mandatory briefing session on 25 Nov 2026 14:00 at Lecture Theatre V322.", "due": "2026-11-25T14:00", "is_promo": False},
            {"title": "Medical Imaging Seminar: Deep Learning in CT", "body": "Guest lecture by Prof. Zhang on 28 Nov 2026 15:30.", "due": "2026-11-28T15:30", "is_promo": False},
            {"title": "Techathon 2027 Slide Deck Preparation", "body": "Preliminary deck due for internal PolyU screening on 11 Jan 2027.", "due": "2027-01-11", "is_promo": False},
        ],
        "emily": [
            {"title": "Data Structures Assignment 3: Balanced Trees", "body": "Submit your C++ implementation and test suite by 28 Nov 2026 23:59.", "due": "2026-11-28T23:59", "is_promo": False},
            {"title": "Computer Architecture Midterm Exam", "body": "In-person exam on 2 Dec 2026 at 10:00 in Sports Hall.", "due": "2026-12-02T10:00", "is_promo": False},
            {"title": "Google Summer of Code Info Session", "body": "Join the virtual briefing on 26 Nov 2026 18:00.", "due": "2026-11-26T18:00", "is_promo": False},
            {"title": "Operating Systems Lab 4: Thread Synchronization", "body": "Due on 5 Dec 2026 23:59 on GitLab.", "due": "2026-12-05T23:59", "is_promo": False},
            {"title": "HKUST Hackathon 2026 Team Registration", "body": "Registration closes 30 Nov 2026 18:00.", "due": "2026-11-30T18:00", "is_promo": False},
        ],
        "kevin": [
            {"title": "Marketing Plan Slide Deck Submission", "body": "Upload team proposal by 30 Nov 2026 18:00.", "due": "2026-11-30T18:00", "is_promo": False},
            {"title": "L'Oreal Brandstorm Case Competition", "body": "Registration deadline: 10 Dec 2026. Top prize travel to Paris.", "due": "2026-12-10", "is_promo": False},
            {"title": "Finance Seminar by Goldman Sachs", "body": "Career talk on 25 Nov 2026 at 16:00.", "due": "2026-11-25T16:00", "is_promo": False},
            {"title": "Business Statistics Quiz 2", "body": "Online quiz on Blackboard closes 3 Dec 2026 23:59.", "due": "2026-12-03T23:59", "is_promo": False},
            {"title": "Management Case Study 4", "body": "Individual memo due on 7 Dec 2026 12:00.", "due": "2026-12-07T12:00", "is_promo": False},
        ],
        "wing": [
            {"title": "Pediatric Nursing Care Plan Assignment", "body": "Submit case study on Blackboard by 29 Nov 2026 23:59.", "due": "2026-11-29T23:59", "is_promo": False},
            {"title": "Nursing Board Licensing Mock Exam", "body": "Paper 1 mock exam scheduled for 4 Dec 2026 09:00.", "due": "2026-12-04T09:00", "is_promo": False},
            {"title": "Community Health Project Final Report", "body": "Group report due on 8 Dec 2026 17:00.", "due": "2026-12-08T17:00", "is_promo": False},
            {"title": "Hospital Infection Control Workshop", "body": "Mandatory session on 26 Nov 2026 10:00.", "due": "2026-11-26T10:00", "is_promo": False},
            {"title": "Clinical Skills Objective Examination (OSCE)", "body": "OSCE stations run on 12 Dec 2026 from 08:30.", "due": "2026-12-12T08:30", "is_promo": False},
        ],
        "alex": [
            {"title": "Interactive Prototype Studio Review", "body": "Bring Figma prototypes and hardware models by 27 Nov 2026 14:00.", "due": "2026-11-27T14:00", "is_promo": False},
            {"title": "Red Dot Junior Design Concept Award", "body": "Submit project board and design rationale by 15 Dec 2026.", "due": "2026-12-15", "is_promo": False},
            {"title": "Design Research Thesis Chapter 1", "body": "Draft due on 2 Dec 2026 23:59.", "due": "2026-12-02T23:59", "is_promo": False},
            {"title": "Digital Fabrication Workshop: CNC Milling", "body": "Hands-on session on 28 Nov 2026 14:00.", "due": "2026-11-28T14:00", "is_promo": False},
            {"title": "Design Portfolio Milestone 2", "body": "Online review on 9 Dec 2026 16:00.", "due": "2026-12-09T16:00", "is_promo": False},
        ],
    }

    persona_academic = academic_streams.get(persona_key, academic_streams["bosco"])
    combined = list(persona_academic) + list(base_promos)
    return combined
