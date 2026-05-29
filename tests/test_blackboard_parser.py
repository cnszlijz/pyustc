from datetime import datetime

from pyustc.blackboard._parser import (
    ASSIGNMENT_AREA_TITLE,
    COURSE_RESOURCE_TITLE,
    parse_ajax_module_params,
    parse_assignment_area,
    parse_assignment_detail,
    parse_course_list,
    parse_course_menu,
    parse_resource_area,
)

BASE_URL = "https://www.bb.ustc.edu.cn/webapps/portal/execute/tabs/tabAction"
FULLWIDTH_COLON = "\N{FULLWIDTH COLON}"


def test_parse_course_list_deduplicates_launcher_links():
    html = """
    <a href="/webapps/blackboard/execute/launcher?type=Course&id=_100_1">Course A</a>
    <a href="/webapps/blackboard/execute/launcher?type=Course&id=_100_1">Course A</a>
    <a href="/webapps/blackboard/execute/launcher?type=Organization&id=_200_1">Org</a>
    <a href="/webapps/blackboard/execute/launcher?type=Course&id=_101_1">Course B</a>
    """

    courses = parse_course_list(html, BASE_URL)

    assert [course.id for course in courses] == ["_100_1", "_101_1"]
    assert courses[0].name == "Course A"
    assert courses[0].url == "https://www.bb.ustc.edu.cn/webapps/blackboard/execute/launcher?type=Course&id=_100_1"


def test_parse_course_list_extracts_xml_cdata_module():
    html = """
    <?xml version="1.0"?>
    <contents><![CDATA[
      <ul class="courseListing">
        <li>
          <a href=" /webapps/blackboard/execute/launcher?type=Course&id=_569_1&url=" target="_top">Bbtrain_2018: Blackboard平台应用帮助课程</a>
        </li>
      </ul>
    ]]></contents>
    """

    courses = parse_course_list(html, BASE_URL)

    assert len(courses) == 1
    assert courses[0].id == "_569_1"
    assert courses[0].name == "Bbtrain_2018: Blackboard平台应用帮助课程"
    assert courses[0].url == "https://www.bb.ustc.edu.cn/webapps/blackboard/execute/launcher?type=Course&id=_569_1&url="


def test_parse_ajax_module_params_deduplicates_modules():
    html = """
    new Ajax.Request('/webapps/portal/execute/tabs/tabAction', {
      method: 'post',
      parameters: 'action=refreshAjaxModule&modId=_22_1&tabId=_2_1&tab_tab_group_id=_2_1'
    });
    new Ajax.Request('/webapps/portal/execute/tabs/tabAction', {
      method: 'post',
      parameters: 'action=refreshAjaxModule&modId=_22_1&tabId=_2_1&tab_tab_group_id=_2_1'
    });
    """

    assert parse_ajax_module_params(html) == [
        {
            "action": "refreshAjaxModule",
            "modId": "_22_1",
            "tabId": "_2_1",
            "tab_tab_group_id": "_2_1",
        }
    ]


def test_parse_course_menu_only_keeps_target_areas():
    html = """
    <ul id="courseMenuPalette_contents" class="courseMenu">
      <li><a href="/webapps/blackboard/content/listContent.jsp?course_id=_100_1&content_id=_1_1&mode=reset">课程主页</a></li>
      <li><a href="/webapps/blackboard/content/listContent.jsp?course_id=_100_1&content_id=_2_1&mode=reset">课程资源</a></li>
      <li><a href="/webapps/blackboard/content/listContent.jsp?course_id=_100_1&content_id=_3_1&mode=reset">作业区</a></li>
      <li><a href="/webapps/blackboard/content/listContent.jsp?course_id=_100_1&content_id=_4_1&mode=reset">讨论版</a></li>
    </ul>
    """

    areas = parse_course_menu(html, BASE_URL)

    assert set(areas) == {COURSE_RESOURCE_TITLE, ASSIGNMENT_AREA_TITLE}
    assert areas[COURSE_RESOURCE_TITLE].id == "_2_1"
    assert areas[ASSIGNMENT_AREA_TITLE].id == "_3_1"


def test_parse_resource_area_extracts_content_items_and_links():
    html = """
    <ul id="content_listContainer">
      <li id="contentListItem:_10_1" class="liItem read">
        <h3><span class="item"><a href="/webapps/blackboard/content/contentWrapper.jsp?content_id=_10_1&course_id=_100_1">Lecture 1</a></span></h3>
        <div class="vtbegenerated"><p>Read the first chapter.</p></div>
        <a href="/bbcswebdav/pid-10-dt-content-rid-1_1/xid-1_1">slides.pdf</a>
      </li>
    </ul>
    """

    resources = parse_resource_area(html, BASE_URL)

    assert len(resources) == 1
    assert resources[0].id == "_10_1"
    assert resources[0].title == "Lecture 1"
    assert resources[0].text == "Read the first chapter."
    assert resources[0].links[-1].title == "slides.pdf"


def test_parse_resource_area_keeps_heading_title_separate_from_attachments():
    html = """
    <ul id="content_listContainer">
      <li id="contentListItem:_180593_1" class="liItem read">
        <h3>Chap2</h3>
        <div class="details">
          已附加文件:
          <a href="/bbcswebdav/pid-180593-dt-content-rid-18454858_1/xid-18454858_1">Chap2(2.1).pdf</a>
          <a href="/bbcswebdav/pid-180593-dt-content-rid-18477932_1/xid-18477932_1">Chap2(2.2-2.3.2).pdf</a>
          <a href="/bbcswebdav/pid-180593-dt-content-rid-18477933_1/xid-18477933_1">Chap2(2.3.3).pdf</a>
        </div>
      </li>
    </ul>
    """

    resources = parse_resource_area(html, BASE_URL)

    assert len(resources) == 1
    assert resources[0].id == "_180593_1"
    assert resources[0].title == "Chap2"
    assert resources[0].url is None
    assert [link.title for link in resources[0].links] == [
        "Chap2(2.1).pdf",
        "Chap2(2.2-2.3.2).pdf",
        "Chap2(2.3.3).pdf",
    ]


def test_parse_assignment_area_extracts_dates_and_requirements():
    html = f"""
    <ul id="content_listContainer">
      <li id="contentListItem:_20_1" class="liItem read">
        <h3><a href="/webapps/assignment/uploadAssignment?content_id=_20_1&course_id=_100_1">Homework 1</a></h3>
        <div class="details">
          截止日期{FULLWIDTH_COLON}2026年5月27日 星期三 23:59
          提交日期{FULLWIDTH_COLON}2026-05-26 12:30
          分值{FULLWIDTH_COLON}100
        </div>
        <div class="vtbegenerated">Submit a PDF file.</div>
      </li>
    </ul>
    """

    assignments = parse_assignment_area(html, BASE_URL)

    assert len(assignments) == 1
    assert assignments[0].id == "_20_1"
    assert assignments[0].title == "Homework 1"
    assert assignments[0].requirements == "Submit a PDF file."
    assert assignments[0].due_at == datetime(2026, 5, 27, 23, 59)
    assert assignments[0].submitted_at == datetime(2026, 5, 26, 12, 30)
    assert assignments[0].points_text == "100"


def test_parse_assignment_area_keeps_list_title_and_parses_chinese_pm_time():
    html = f"""
    <ul id="content_listContainer">
      <li id="contentListItem:_161109_1" class="liItem read">
        <h3>
          <a href="/webapps/assignment/uploadAssignment?content_id=_161109_1&amp;course_id=_28647_1&amp;group_id=&amp;mode=view">email writing</a>
        </h3>
        <div class="details">
          截止日期{FULLWIDTH_COLON}2025年3月24日 下午11:59
          作业文件 <a href="/bbcswebdav/pid-161109-dt-content-rid-1_1/xid-1_1">prompt.pdf</a>
          分值{FULLWIDTH_COLON}100
        </div>
        <div class="vtbegenerated">
          Your friend Mei Tan wants to email English teacher Helen Chan.
        </div>
        <a href="/webapps/assignment/download?course_id=_28647_1&amp;attempt_id=_1276486_1&amp;file_id=_1469265_1&amp;fileName=email.docx">email.docx</a>
      </li>
    </ul>
    """

    assignments = parse_assignment_area(html, BASE_URL)

    assert len(assignments) == 1
    assert assignments[0].title == "email writing"
    assert assignments[0].due_at == datetime(2025, 3, 24, 23, 59)
    assert assignments[0].due_text == "2025年3月24日 下午11:59"
    assert assignments[0].points_text == "100"
    assert [link.title for link in assignments[0].links] == ["prompt.pdf"]
    assert len(assignments[0].submissions) == 1
    assert assignments[0].submissions[0].attempt_id == "_1276486_1"
    assert assignments[0].submissions[0].file_id == "_1469265_1"
    assert assignments[0].submissions[0].file_name == "email.docx"


def test_parse_assignment_detail_enriches_assignment():
    assignment = parse_assignment_area(
        """
        <li id="contentListItem:_20_1" class="liItem">
          <h3><a href="/webapps/assignment/uploadAssignment?content_id=_20_1&course_id=_100_1">Homework 1</a></h3>
        </li>
        """,
        BASE_URL,
    )[0]
    html = """
    <h1>Homework 1 Detail</h1>
    <div>Due Date: Wednesday, May 27, 2026 11:59 PM CST</div>
    <div>Submitted: May 26, 2026 12:30 PM CST</div>
    <div class="vtbegenerated">Detailed assignment requirements.</div>
    """

    enriched = parse_assignment_detail(html, BASE_URL, assignment)

    assert enriched.title == "Homework 1"
    assert enriched.requirements == "Detailed assignment requirements."
    assert enriched.due_at == datetime(2026, 5, 27, 23, 59)
    assert enriched.submitted_at == datetime(2026, 5, 26, 12, 30)


def test_parse_assignment_detail_does_not_replace_title_with_course_heading_or_nav_links():
    assignment = parse_assignment_area(
        """
        <li id="contentListItem:_161109_1" class="liItem">
          <h3><a href="/webapps/assignment/uploadAssignment?content_id=_161109_1&course_id=_28647_1&group_id=&mode=view">email writing</a></h3>
        </li>
        """,
        BASE_URL,
    )[0]
    html = f"""
    <a href="/webapps/login/?action=logout">注销</a>
    <a href="http://www.blackboard.com/">主页</a>
    <h1>商务英语沟通</h1>
    <div id="contentPanel">
      <div>截止日期{FULLWIDTH_COLON}2025年3月24日 下午11:59</div>
      <div class="vtbegenerated">Please read and rewrite it.</div>
      <a href="/webapps/blackboard/content/listContent.jsp?content_id=_1_1&amp;course_id=_28647_1">确定</a>
      <a href="/webapps/assignment/download?course_id=_28647_1&amp;attempt_id=_1276486_1&amp;file_id=_1469265_1&amp;fileName=email.docx">email.docx</a>
    </div>
    """

    enriched = parse_assignment_detail(html, BASE_URL, assignment)

    assert enriched.title == "email writing"
    assert enriched.due_at == datetime(2025, 3, 24, 23, 59)
    assert enriched.links == assignment.links
    assert len(enriched.submissions) == 1
    assert enriched.submissions[0].attempt_id == "_1276486_1"
