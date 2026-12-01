#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PDF文本替换工具
直接在PDF上替换英文文本为中文文本，保持原有格式和图片
"""

import os
import shutil
import sys
import fitz  # PyMuPDF
from datetime import datetime
from typing import Dict, List

def get_available_chinese_font():
    """
    获取可用的中文字体
    
    Returns:
        tuple: (字体名称, 字体文件路径) 或 (None, None)
    """
    # 常见的中文字体名称列表
    chinese_fonts = [
        "china-s",      # PyMuPDF内置中文简体
        "china-t",      # PyMuPDF内置中文繁体
        "cjk",          # CJK字体
    ]
    
    # Windows系统字体路径
    windows_fonts_dir = r"C:\Windows\Fonts"
    system_chinese_fonts = [
        ("simsun.ttc", "simsun"),       # 宋体
        ("simhei.ttf", "simhei"),       # 黑体
        ("msyh.ttc", "microsoftyahei"), # 微软雅黑
        ("arial.ttf", "arial"),         # Arial
    ]
    
    # 首先测试PyMuPDF内置字体
    test_doc = fitz.open()
    test_page = test_doc.new_page()
    
    for font in chinese_fonts:
        try:
            test_page.insert_text((10, 20), "测试中文", fontname=font, fontsize=12)
            test_doc.close()
            print(f"找到可用内置中文字体: {font}")
            return font, None
        except:
            continue
    
    test_doc.close()
    
    # 如果内置字体不可用，尝试系统字体
    if os.path.exists(windows_fonts_dir):
        for font_file, font_name in system_chinese_fonts:
            font_path = os.path.join(windows_fonts_dir, font_file)
            if os.path.exists(font_path):
                print(f"找到系统中文字体文件: {font_path}")
                return font_name, font_path
    
    print("WARNING: 未找到任何中文字体，将使用默认字体")
    return None, None

def load_text_mappings(mappings_file: str) -> Dict[str, str]:
    """
    从文件加载文本映射表
    
    Args:
        mappings_file: 映射文件路径
        
    Returns:
        Dict[str, str]: 英文到中文的映射字典
    """
    mappings = {}
    
    if not os.path.exists(mappings_file):
        print(f"WARNING: 映射文件不存在: {mappings_file}")
        return mappings
    
    try:
        with open(mappings_file, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    # 解析格式: "English" -> "Chinese"
                    if ' -> ' in line:
                        parts = line.split(' -> ', 1)
                        if len(parts) == 2:
                            english = parts[0].strip('"')
                            chinese = parts[1].strip('"')
                            if english and chinese:
                                mappings[english] = chinese
        
        print(f"从文件加载了 {len(mappings)} 个文本映射")
        return mappings
        
    except Exception as e:
        print(f"ERROR: 加载映射文件失败: {e}")
        return {}

def replace_text_in_pdf(input_pdf: str, output_pdf: str, mappings: Dict[str, str]) -> bool:
    """
    在PDF中替换文本
    
    Args:
        input_pdf: 输入PDF路径
        output_pdf: 输出PDF路径
        mappings: 文本映射字典
        
    Returns:
        bool: 成功状态
    """
    try:
        print(f"正在处理PDF: {input_pdf}")
        print(f"输出路径: {output_pdf}")
        
        # 打开PDF文档
        doc = fitz.open(input_pdf)
        total_replacements = 0
        
        # 检测可用的中文字体
        chinese_font, font_file = get_available_chinese_font()
        
        # 处理每一页
        for page_num in range(len(doc)):
            page = doc.load_page(page_num)
            print(f"处理第 {page_num + 1} 页...")
            
            page_replacements = 0
            
            # 对每个映射进行替换
            for english_text, chinese_text in mappings.items():
                try:
                    # 查找并替换文本
                    text_instances = page.search_for(english_text)
                    
                    if text_instances:
                        if len(text_instances) > 1:
                            print(f"    找到 {len(text_instances)} 个 '{english_text}' 实例")
                        for inst_idx, inst in enumerate(text_instances):
                            # 获取文本的矩形区域
                            rect = fitz.Rect(inst)
                            
                            # 删除原文本（用白色矩形覆盖）
                            page.draw_rect(rect, color=(1, 1, 1), fill=(1, 1, 1))
                            
                            # 插入中文文本
                            # 计算合适的字体大小
                            font_size = min(rect.height * 0.8, 12)
                            if font_size < 6:
                                font_size = 6
                            
                            # 插入中文文本，使用检测到的中文字体
                            if chinese_font:
                                try:
                                    if font_file:
                                        # 使用系统字体文件
                                        page.insert_text(
                                            (rect.x0, rect.y0 + rect.height * 0.8),
                                            chinese_text,
                                            fontfile=font_file,
                                            fontsize=font_size,
                                            color=(0, 0, 0)
                                        )
                                    else:
                                        # 使用内置字体名称
                                        page.insert_text(
                                            (rect.x0, rect.y0 + rect.height * 0.8),
                                            chinese_text,
                                            fontname=chinese_font,
                                            fontsize=font_size,
                                            color=(0, 0, 0)
                                        )
                                except Exception as e:
                                    # 如果指定字体失败，使用默认字体
                                    page.insert_text(
                                        (rect.x0, rect.y0 + rect.height * 0.8),
                                        chinese_text,
                                        fontsize=font_size,
                                        color=(0, 0, 0)
                                    )
                            else:
                                # 没有中文字体，尝试使用默认字体
                                page.insert_text(
                                    (rect.x0, rect.y0 + rect.height * 0.8),
                                    chinese_text,
                                    fontsize=font_size,
                                    color=(0, 0, 0)
                                )
                            
                            page_replacements += 1
                            total_replacements += 1
                            
                except Exception as e:
                    # 如果某个替换失败，继续处理其他的
                    continue
            
            if page_replacements > 0:
                print(f"  第 {page_num + 1} 页替换了 {page_replacements} 处文本")
        
        # 保存修改后的PDF
        doc.save(output_pdf)
        doc.close()
        
        # 检查输出文件
        if os.path.exists(output_pdf):
            file_size = os.path.getsize(output_pdf) / 1024
            print(f"\nSUCCESS: PDF文本替换完成!")
            print(f"总替换次数: {total_replacements}")
            print(f"输出文件大小: {file_size:.1f} KB")
            print(f"输出文件: {output_pdf}")
            return True
        else:
            print("ERROR: 输出文件未生成")
            return False
            
    except Exception as e:
        print(f"ERROR: PDF处理失败: {e}")
        return False

def create_chinese_pdf_from_english(english_pdf: str, output_dir: str = None, 
                                   mappings_file: str = None) -> bool:
    """
    从英文PDF创建中文PDF
    
    Args:
        english_pdf: 英文PDF路径
        output_dir: 输出目录
        mappings_file: 映射文件路径
        
    Returns:
        bool: 成功状态
    """
    print("=" * 80)
    print("PDF英文转中文工具")
    print("=" * 80)
    
    # 检查输入文件
    if not os.path.exists(english_pdf):
        print(f"ERROR: 英文PDF文件不存在: {english_pdf}")
        return False
    
    # 设置输出目录
    if output_dir is None:
        output_dir = os.path.dirname(english_pdf)
    
    # 设置映射文件路径
    if mappings_file is None:
        # 优先使用过滤后的映射文件
        filtered_mappings = os.path.join(output_dir, "text_mappings_filtered.txt")
        if os.path.exists(filtered_mappings):
            mappings_file = filtered_mappings
        else:
            mappings_file = os.path.join(output_dir, "text_mappings.txt")
    
    # 加载文本映射
    print("加载文本映射表...")
    mappings = load_text_mappings(mappings_file)
    
    if not mappings:
        print("ERROR: 没有可用的文本映射")
        return False
    
    # 生成输出文件名
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = os.path.splitext(os.path.basename(english_pdf))[0]
    output_filename = f"{base_name}_中文版_{timestamp}.pdf"
    output_path = os.path.join(output_dir, output_filename)
    
    print(f"输出文件: {output_filename}")
    
    # 执行文本替换
    success = replace_text_in_pdf(english_pdf, output_path, mappings)
    
    if success:
        print(f"\n✅ 转换完成!")
        print(f"📁 中文PDF已生成: {output_filename}")
        return True
    else:
        print(f"\n❌ 转换失败!")
        return False

def main():
    """命令行入口: <english_pdf> <mappings_file> <output_dir>"""
    if len(sys.argv) != 4:
        print("用法: python pdf_text_replacer.py <english_pdf> <mappings_file> <output_dir>")
        return False
    english_pdf, mappings_file, output_dir = sys.argv[1:4]

    # 执行转换
    success = create_chinese_pdf_from_english(
        english_pdf=english_pdf,
        output_dir=output_dir,
        mappings_file=mappings_file
    )

    if success:
        print(f"\n🎉 任务完成!")
    else:
        print(f"\n💥 任务失败!")

    return success

if __name__ == "__main__":
    main() 