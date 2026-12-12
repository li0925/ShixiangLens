"""Public identity. Legacy storage identifiers stay stable across upgrades."""
from pathlib import Path

NAME = '拾像 Lens'
VERSION = '5.0.0'
TEAM = '空天遥感数学交叉技术创新中心'
TAGLINE = '截图 · 标注 · 识字'
ASSETS = Path(__file__).resolve().parent / 'assets'


def icon():
    from PyQt5.QtGui import QIcon
    return QIcon(str(ASSETS / 'lens.ico'))


def guide(capture='F1',paste='F3',ocr='Ctrl+Alt+O'):
    return (f'截图    {capture} 拖动框选或点击窗口，拉边框修改范围。\n'
        '框选后直接按 A 画箭头、R 画矩形、T 写字、P 画笔、M 实色遮挡。\n'
        '点击调色圆点设置颜色、粗细与字号。更多工具收在 •••。\n'
        '输入文字时 Enter 确认，Shift+Enter 换行。Esc 分步返回。\n'
        f'Enter 复制图片，{paste} 直接贴到桌面。贴图保留本次标注的撤销记录。\n\n'
        f'识字    {ocr} 框选，松手即识别。也可在选区或贴图上按住 Ctrl 拖选。\n'
        '点选文字行，拖选多行，双击校对。Ctrl+A 全选，Ctrl+C 复制，Ctrl+S 保存 TXT。\n'
        '多栏结果可切换阅读顺序。表格模式用制表符分列，请核对数字和公式。\n'
        '识别在本机完成，取消识别保留剪贴板内容。\n\n'
        f'贴图    桌面按 {paste} 贴出剪贴板。空格切换工具栏，双击隐藏，Shift+双击缩略。\n'
        '滚轮缩放，Ctrl+滚轮调透明度。1 / 2 旋转，3 / 4 翻转，右键管理贴图。\n'
        'Ctrl+Z 撤销，Ctrl+Y 重做，Ctrl+S 保存，Ctrl+W 关闭。\n'
        '两张贴图右键选双图卷帘对比，拖动分界线，X 交换，0 复位。\n\n'
        '托盘    单击打开面板，右键管理贴图、修改热键或退出。被占用的快捷键会自动重试。\n'
        '本地恢复保存合成图片，不保留跨重启撤销历史。可在首选项关闭。')
