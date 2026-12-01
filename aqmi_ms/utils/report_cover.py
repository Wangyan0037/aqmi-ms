# -*- coding: utf-8 -*-
"""多光谱处理报告首页预览图增亮.

Metashape exportReport 的封面图按反射率原始量程渲染, 植被反射率很低
(G/R 中位 ~0.04), 封面影像整体发暗难辨。此模块在报告导出后, 用已导出的
ms.tif 自行合成明亮预览(近天然色 G,R,RE + 1-99 百分位拉伸 + 伽马提亮),
并替换 PDF 首页里最大的图片对象。

替换图垫在与原图一致的白色方形画布上(ms.tif 长宽比与页面显示矩形不符,
直接替换会被拉伸变形); 直接改写原图像 xref 的字典与 JPEG 流(与
Metashape 原生 DCTDecode 一致), 不用 page.replace_image —— 它会新增
图片对象且默认不压缩, 文件从 0.7MB 涨到 25MB。依赖 numpy/GDAL/
PyMuPDF/Pillow, Metashape 内嵌 Python 没有 GDAL —— 与 NDVI/金字塔一致,
派发到项目 venv 子进程执行。
"""


def brighten_report_cover_via_venv(pdf_path, ms_tif_path,
                                   band_indices=(0, 1, 2), gamma=0.45,
                                   canvas_size=2048, jpeg_quality=88):
    """用 ms.tif 合成明亮预览并替换报告首页图(原地覆盖 PDF)。

    Args:
        pdf_path: processing_report_multispectral.pdf 路径
        ms_tif_path: 已导出的多波段反射率 ms.tif
        band_indices: (R,G,B 显示通道)对应的波段下标; 默认 (0,1,2)=G,R,RE 近天然色
        gamma: 伽马提亮系数, <1 提亮; 默认 0.45
        canvas_size: 白色方形画布边长(与 Metashape 原封面图一致)
        jpeg_quality: 替换图的 JPEG 质量
    """
    from aqmi_ms.utils.gdal import _run_project_venv_code

    code = (
        "import io, os, time\n"
        "import numpy as np, fitz\n"
        "from osgeo import gdal\n"
        "from PIL import Image\n"
        "gdal.UseExceptions()\n"
        f"pdf, tif, bands = {pdf_path!r}, {ms_tif_path!r}, {tuple(band_indices)!r}\n"
        f"gamma, S, q = {gamma!r}, {int(canvas_size)!r}, {int(jpeg_quality)!r}\n"
        # 降采样读取(封面预览无需全分辨率)
        "ds = gdal.Open(tif, gdal.GA_ReadOnly)\n"
        "scale = S / max(ds.RasterXSize, ds.RasterYSize)\n"
        "w = max(1, int(round(ds.RasterXSize * scale)))\n"
        "h = max(1, int(round(ds.RasterYSize * scale)))\n"
        "arr = ds.ReadAsArray(buf_xsize=w, buf_ysize=h)\n"
        "ds = None\n"
        "rgb = np.full((h, w, 3), 255, np.uint8)\n"
        "for c, bi in enumerate(bands):\n"
        "    band = arr[bi].astype(np.float64)\n"
        "    valid = band[(band >= 0) & (band <= 1.0)]\n"
        "    if valid.size < 100:\n"
        "        raise RuntimeError('ms.tif 有效像元过少, 无法合成预览')\n"
        "    lo, hi = np.percentile(valid, (1, 99))\n"
        "    x = np.clip((band - lo) / max(hi - lo, 1e-6), 0, 1) ** gamma\n"
        "    rgb[..., c] = (x * 255).astype(np.uint8)\n"
        # 背景填白: 兼容 >1.5 的填充值与 -9999 nodata 两种约定
        "for bi in bands:\n"
        "    band = arr[bi]\n"
        "    rgb[(band > 1.5) | (band < 0)] = 255\n"
        # 居中垫到白色方形画布, 避免被页面显示矩形拉伸变形
        "canvas = np.full((S, S, 3), 255, np.uint8)\n"
        "y0, x0 = (S - h) // 2, (S - w) // 2\n"
        "canvas[y0:y0 + h, x0:x0 + w] = rgb\n"
        "buf = io.BytesIO()\n"
        "Image.fromarray(canvas).save(buf, 'JPEG', quality=q)\n"
        "jpeg = buf.getvalue()\n"
        "doc = fitz.open(pdf)\n"
        "page = doc[0]\n"
        "imgs = page.get_images(full=True)\n"
        "if not imgs:\n"
        "    raise RuntimeError('报告首页未找到图片对象')\n"
        "xref = max(imgs, key=lambda t: t[2] * t[3])[0]\n"
        # 原位改写该 xref: 换成等尺寸 DCTDecode JPEG(与原生格式一致, 不新增对象)。
        # 注意顺序: update_stream(compress=0) 会自己清掉 /Filter, 所以
        # xref_set_key 必须放在写流之后, 否则字典按无滤镜解码裸 JPEG 字节得黑图
        "doc.update_stream(xref, jpeg, compress=0)\n"
        "doc.xref_set_key(xref, 'Width', str(S))\n"
        "doc.xref_set_key(xref, 'Height', str(S))\n"
        "doc.xref_set_key(xref, 'ColorSpace', '/DeviceRGB')\n"
        "doc.xref_set_key(xref, 'BitsPerComponent', '8')\n"
        "doc.xref_set_key(xref, 'Filter', '/DCTDecode')\n"
        "doc.xref_set_key(xref, 'SMask', 'null')\n"
        "doc.xref_set_key(xref, 'Decode', 'null')\n"
        "doc.xref_set_key(xref, 'DecodeParms', 'null')\n"
        "out_pdf = pdf + '.tmp.pdf'\n"
        "doc.save(out_pdf, garbage=3)\n"
        "doc.close()\n"
        # Windows: 目标可能被 PDF 查看器/杀软短暂占用, 短重试后仍失败则报错
        "last = None\n"
        "for _ in range(3):\n"
        "    try:\n"
        "        os.replace(out_pdf, pdf)\n"
        "        last = None\n"
        "        break\n"
        "    except PermissionError as e:\n"
        "        last = e\n"
        "        time.sleep(0.5)\n"
        "if last is not None:\n"
        "    os.remove(out_pdf)\n"
        "    raise RuntimeError(f'报告文件被占用, 无法原地更新(请关闭正在查看该 PDF 的程序): {last}')\n"
        "print(f'报告首页预览已增亮替换: {pdf} (xref={xref}, bands={bands}, "
        "gamma={gamma}, jpeg={len(jpeg)//1024}KB)')\n"
    )
    _run_project_venv_code(code, "report cover brightening")
    return {"action": "brighten_report_cover", "pdf": pdf_path, "gamma": gamma}
