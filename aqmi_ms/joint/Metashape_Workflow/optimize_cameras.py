import Metashape
import time


def optimize_cameras(chunk, fit_f=True, fit_cx=True, fit_cy=True, fit_b1=False, fit_b2=False,
                     fit_k1=True, fit_k2=True, fit_k3=True, fit_k4=False, fit_p1=True, fit_p2=True,
                     fit_corrections=False, adaptive_fitting=False, tiepoint_covariance=False):
    """
    优化相机参数和连接点。

    默认参数对齐 Metashape GUI「优化相机对齐」对话框默认值：
    f/cx/cy/k1/k2/k3/p1/p2 开；b1/b2/k4 关；
    自适应拟合 / 连接点协方差 / 附加校正 关。

    Args:
        chunk: Metashape.Chunk 对象
        fit_f: 是否优化焦距系数
        fit_cx: 是否优化X主点坐标
        fit_cy: 是否优化Y主点坐标
        fit_b1: 是否优化纵横比
        fit_b2: 是否优化偏斜系数
        fit_k1-k4: 是否优化径向畸变系数
        fit_p1, fit_p2: 是否优化切向畸变系数
        fit_corrections: 是否优化附加校正
        adaptive_fitting: 是否启用畸变系数的自适应拟合
        tiepoint_covariance: 是否估计连接点协方差矩阵

    Returns:
        bool: 优化是否成功
    """
    try:
        aligned_cameras = sum(1 for camera in chunk.cameras if camera.transform)
        if aligned_cameras == 0:
            print("错误: 没有对齐的相机，请先执行相机对齐")
            return False

        if aligned_cameras < 3:
            print("警告: 对齐的相机数量较少，优化效果可能不理想")

        print("开始优化多光谱相机参数...")
        print(f"对齐的相机数量: {aligned_cameras}")
        from Metashape_Workflow.param_report import print_param_block

        print_param_block(
            "相机优化参数设置 (vs Metashape GUI默认)",
            [
                ("fit_f", fit_f, True),
                ("fit_cx", fit_cx, True),
                ("fit_cy", fit_cy, True),
                ("fit_b1", fit_b1, False),
                ("fit_b2", fit_b2, False),
                ("fit_k1", fit_k1, True),
                ("fit_k2", fit_k2, True),
                ("fit_k3", fit_k3, True),
                ("fit_k4", fit_k4, False),
                ("fit_p1", fit_p1, True),
                ("fit_p2", fit_p2, True),
                ("fit_corrections", fit_corrections, False),
                ("adaptive_fitting", adaptive_fitting, False),
                ("tiepoint_covariance", tiepoint_covariance, False),
            ],
        )

        start_time = time.time()

        chunk.optimizeCameras(
            fit_f=fit_f,
            fit_cx=fit_cx,
            fit_cy=fit_cy,
            fit_b1=fit_b1,
            fit_b2=fit_b2,
            fit_k1=fit_k1,
            fit_k2=fit_k2,
            fit_k3=fit_k3,
            fit_k4=fit_k4,
            fit_p1=fit_p1,
            fit_p2=fit_p2,
            fit_corrections=fit_corrections,
            adaptive_fitting=adaptive_fitting,
            tiepoint_covariance=tiepoint_covariance
        )

        elapsed = time.time() - start_time
        minutes = int(elapsed // 60)
        seconds = int(elapsed % 60)
        if minutes > 0:
            final_time = f"{minutes}分{seconds:02d}秒"
        else:
            final_time = f"{seconds}秒"

        print(f"\n多光谱相机优化完成，耗时: {final_time}")

        optimized_cameras = sum(1 for camera in chunk.cameras if camera.transform)
        print(f"优化后的相机数量: {optimized_cameras}")

        if optimized_cameras < aligned_cameras:
            print(f"优化后相机数量减少了 {aligned_cameras - optimized_cameras} 个")

        return True

    except Exception as e:
        print(f"\n优化多光谱相机时发生错误: {str(e)}")
        return False
