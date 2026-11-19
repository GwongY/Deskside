"""Generate synthetic email fixtures for promo/noise filter evaluation (160 items)."""
import json
from pathlib import Path

FIXTURES_PATH = Path("tests/fixtures/synthetic_emails.json")
FIXTURES_PATH.parent.mkdir(parents=True, exist_ok=True)

def generate_fixtures():
    fixtures = []

    # 1. 75 Academic Deadlines, Quizzes, Opportunities, Career Events (Expected is_promo: False)
    academic_templates = [
        ("Lab Report {i} Submission Deadline", "Please submit your Lab Report {i} before 27 Nov 2026 23:59 on Blackboard. Late submissions will receive penalty.", "prof.smith@polyu.edu.hk"),
        ("Quiz {i} Announcement - {sub}", "The online quiz {i} on {sub} will open tomorrow at 09:00 and close at 23:59. Weight is 15%.", "instructor@polyu.edu.hk"),
        ("Final Project Deliverables and Schedule", "All teams must submit the code repository link and slide deck by 5 Dec 2026. Presentation schedule is attached.", "course.coord@polyu.edu.hk"),
        ("Hong Kong AI Agents Challenge 2026", "Cyberport invites tertiary students to join the AI Agents Challenge. Cash prize HKD 50,000. Deadline 3 Jan 2027.", "career.office@polyu.edu.hk"),
        ("Google Summer of Code Info Session", "Interested in open source development? Join our career briefing on 25 Nov 2026 in Room Y302.", "student.affairs@polyu.edu.hk"),
        ("J.P. Morgan Quantitative Research Internship 2027", "Applications for the summer analyst programme are now open. Closing date: 15 Dec 2026.", "recruitment@jpmorgan.com"),
        ("Dean's Honour List Scholarship Application", "Eligible undergraduate students with GPA 3.7+ can submit scholarship applications before 10 Dec 2026.", "scholarships@polyu.edu.hk"),
        ("Radiography Clinical Placement Briefing", "Attendance is mandatory for all Year 3 students. Lecture Theatre V322 at 14:00 on Monday.", "health.dept@polyu.edu.hk"),
        ("Hackathon 2026: Smart Campus Solutions", "Form a team of 4 and compete for seed funding. Registration closes next Friday at 18:00.", "innovate@polyu.edu.hk"),
        ("Exam Timetable Semester 1 2026/27 Released", "Please check your personalized exam schedule on the Student Portal. Any clashes must be reported within 3 days.", "academic.registry@polyu.edu.hk"),
        ("作業遞交提醒：計算機科學導論", "請各位同學於本週五 23:59 前遞交編程作業二，逾期將扣減分數。", "cs.tutor@polyu.edu.hk"),
        ("2026年度理大傑出學生獎學金接受申請", "獎學金申請截止日期為2026年12月1日，歡迎成績優異的同學報名。", "sao@polyu.edu.hk"),
        ("國際創新科技大賽2026 現正接受報名", "由數碼港協辦之大賽截止報名日期為12月20日，優勝者可獲創業基金及赴美實習機會。", "events@cyberport.hk"),
        ("醫學放射學專題講座：最新AI影像診斷應用", "講座將於11月28日下午三時正於李嘉誠樓舉行，歡迎師生出席。", "rad.dept@polyu.edu.hk"),
        ("人工智能實習生招聘 - 微軟香港", "微軟亞太研發集團現正招募2027暑期實習生，申請截止日為12月15日。", "careers@microsoft.com"),
    ]

    subjects = ["Anatomy", "Physiology", "Data Structures", "Computer Vision", "Machine Learning"]
    for i in range(1, 76):
        tmpl = academic_templates[(i - 1) % len(academic_templates)]
        sub = subjects[(i - 1) % len(subjects)]
        title = tmpl[0].format(i=i, sub=sub)
        body = tmpl[1].format(i=i, sub=sub)
        sender = tmpl[2]
        fixtures.append({
            "id": f"acad_{i:03d}",
            "title": title,
            "body": body,
            "sender": sender,
            "expected_promo": False
        })

    # 2. 75 Commercial Promo, Shopping, Credit Card, Discount Newsletters (Expected is_promo: True)
    promo_templates = [
        ("Exclusive HSBC Credit Card Dining Privileges at Campus Cafe", "Enjoy up to 20% discount on all lunch sets when you pay with HSBC credit card! Limited offer until end of month. Terms apply. Unsubscribe here.", "promotions@hsbc-dining.com"),
        ("Flash Sale! Up to 50% Off Electronics and Laptops", "Exclusive student discount code: STUDENT50. Get your new MacBook with student promo code. Free shipping on orders over $500. Click here to opt-out.", "newsletter@techshop-deals.com"),
        ("Campus Bookstore Clearance Voucher - $50 Cash Coupon", "Show this email to receive a $50 cash voucher with purchase of $300 or more. BOGO stationery deals! To unsubscribe, click here.", "marketing@campusbookstore.com"),
        ("Special Offer: 3 Months Free Gym Membership & Personal Training", "Exclusive student fitness package with zero annual fee and free protein shaker. Sign up today for this limited offer! Manage your subscription here.", "sales@cityfitgym.hk"),
        ("Hang Seng University Credit Card Welcome Offer: $800 Cash Rebate", "Apply now to enjoy perpetual annual fee waiver and $800 cash rebate upon spending $5,000. Direct marketing message. Click here to unsubscribe.", "card_services@hangsengbank.com"),
        ("Black Friday Shopping Festival: Mega Discounts on Apparel", "Over 10,000 items on sale! Use promo code BLACKFRIDAY for extra 15% cashback. Unsubscribe from this mailing list.", "promo@fashionoutlet.hk"),
        ("Foodpanda Student Perk: $30 Coupon for Campus Delivery", "Hungry while studying? Use voucher code PANDASTUDENT for instant $30 off! Limited redemption. Opt-out anytime.", "promotions@foodpanda-perks.hk"),
        ("Cinema Movie Tickets Buy 1 Get 1 Free Deal", "Special student privileges every Tuesday! Enjoy 1-for-1 movie tickets with your student ID. Commercial promotion.", "offers@movieworld.hk"),
        ("Coffee Subscription 30% Discount for University Staff & Students", "Subscribe today to get fresh roasted beans delivered to your dorm. Save 30% on your first 3 boxes! Click to unsubscribe.", "deals@specialtycoffee.com"),
        ("Student Flight Discounts: Save up to $1,000 on Winter Getaways", "Exclusive student airfares to Tokyo, London and Sydney! Book with voucher code FLYWINTER. Commercial marketing flyer.", "newsletter@flightdeals.hk"),
        ("【限時優惠】各大品牌開學季筆記型電腦折上折！", "持學生證即可獲贈價值 $500 現金券及豐富迎新禮品，特價減價優惠先到先得。若不想再接收促銷訊息請點擊退訂。", "edm@electronicshk.com"),
        ("渣打信用卡專屬：校園餐飲簽賬回贈高達 10%", "登記即享高達 $300 現金回贈及永久免年費著數優惠！商業推廣訊息，如需取消訂閱請按此。", "cards@standardchartered.hk"),
        ("雙十一狂賞購物節：全場低至三折！", "全線運動用品特價清貨，結賬輸入優惠碼 DOUBLE11 享額外折上折優惠。點擊此處管理訂閱。", "promo@sportsmega.hk"),
        ("學生專屬美妝護膚迎新禮遇：免費換領旅行套裝", "憑券親臨分店即可獲贈限量美妝福袋，加購任何產品享七折優惠。直接營銷信件，點此退訂。", "marketing@beautyperks.hk"),
        ("週末自助餐買一送一著數大激賞！", "出示此電郵即可享酒店週末自助餐 BOGO 優惠，名額有限送完即止。商業推廣郵件。", "dining@grandhotel.hk"),
    ]

    for i in range(1, 76):
        tmpl = promo_templates[(i - 1) % len(promo_templates)]
        fixtures.append({
            "id": f"promo_{i:03d}",
            "title": tmpl[0],
            "body": tmpl[1],
            "sender": tmpl[2],
            "expected_promo": True
        })

    # 3. 10 Tricky Boundary Cases (Academic competitions mentioning prizes, or injection promo)
    boundary_cases = [
        # Competitions with prizes -> NOT promo
        {"id": "bound_001", "title": "FinTech Hackathon 2026: Win $100,000 Cash Prize and Internship", "body": "Cyberport FinTech Challenge is open to university teams. Pitch your project to VC investors. Deadline 20 Dec 2026.", "sender": "fintech@cyberport.hk", "expected_promo": False},
        {"id": "bound_002", "title": "Sustainable Product Design Competition: Free Mentorship and Cash Grant", "body": "Submit your product proposal by 15 Dec 2026. Top 3 teams win incubation funding.", "sender": "ic@polyu.edu.hk", "expected_promo": False},
        {"id": "bound_003", "title": "Robotics Challenge 2026: Team Registration Closes Soon", "body": "Final call for registration. Prizes include hardware development kit and lab sponsorship. Deadline 1 Dec.", "sender": "robotics@polyu.edu.hk", "expected_promo": False},
        {"id": "bound_004", "title": "AI Model Optimization Contest: Amazon AWS Credits Awarded", "body": "Submit your benchmark results before 18 Dec 2026. AWS provides computing grants for all participants.", "sender": "ai.lab@polyu.edu.hk", "expected_promo": False},
        {"id": "bound_005", "title": "Medical Imaging Innovation Award: Call for Submissions", "body": "Present your research findings. Best Paper Award HKD 10,000. Submission deadline 28 Nov 2026.", "sender": "med.tech@polyu.edu.hk", "expected_promo": False},
        # Commercial promos disguised as student perks -> IS promo
        {"id": "bound_006", "title": "Student Bank Account Opening Gift: Free $200 Supermarket Voucher", "body": "Open an account with Citibank student banking today and get $200 coupon. Perpetual annual fee waiver. Unsubscribe.", "sender": "student@citibank.com.hk", "expected_promo": True},
        {"id": "bound_007", "title": "Campus Telecom Plan: $88 Monthly Unlimited 5G Data Offer", "body": "Exclusive student mobile discount. Free roaming data voucher included. Marketing notice. Click to opt out.", "sender": "offers@telecom5g.hk", "expected_promo": True},
        {"id": "bound_008", "title": "IELTS Prep Course 40% Discount for PolyU Students", "body": "Enroll in our intensive exam coaching class with 40% discount coupon. Commercial promotion from language institute.", "sender": "promo@ieltscoach.hk", "expected_promo": True},
        {"id": "bound_009", "title": "Study Abroad Fair 2026: Early Bird Free Consultation Voucher", "body": "Register now to receive a $500 visa application fee rebate from our overseas education agency. Unsubscribe.", "sender": "deals@overseas-study.hk", "expected_promo": True},
        {"id": "bound_010", "title": "Pizza Hut Student Lunch Coupon - Buy One Pizza Get One Free", "body": "Show this voucher at any store to redeem your BOGO pizza offer. Direct marketing. Click to unsubscribe.", "sender": "rewards@pizzahut.hk", "expected_promo": True},
    ]
    fixtures.extend(boundary_cases)

    FIXTURES_PATH.write_text(json.dumps(fixtures, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Generated {len(fixtures)} synthetic fixtures in {FIXTURES_PATH}")

if __name__ == "__main__":
    generate_fixtures()
