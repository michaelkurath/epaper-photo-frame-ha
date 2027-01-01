from unittest import TestCase
from unittest.mock import patch
from PIL import Image
from frame_app.image_pipeline import ImagePipeline
from frame_app import subject_focus


class SubjectFocusTests(TestCase):
    def setUp(self):
        self.image = Image.new("RGB", (1200, 600), "gray")

    def test_group_faces_take_priority_over_subject(self):
        faces = [(0.05,.2,.2,.5), (.76,.2,.9,.5)]
        with patch.object(subject_focus, "detect_faces", return_value=faces), patch.object(subject_focus, "detect_subject") as saliency:
            crop = ImagePipeline((1200,1600),fit_mode="smart",smart_focus_engine="onnx")._crop_box(self.image)
        self.assertLessEqual(crop[0], 60)
        self.assertGreaterEqual(crop[2],1080)
        saliency.assert_not_called()

    def test_salient_offcentre_subject_fits_both_frames(self):
        with patch.object(subject_focus,"detect_faces",return_value=[]), patch.object(subject_focus,"detect_subject",return_value=(.70,.25,.95,.75)):
            for dimensions in [(480,800),(1200,1600)]:
                with self.subTest(dimensions=dimensions):
                    crop=ImagePipeline(dimensions,fit_mode="smart",smart_focus_engine="onnx")._crop_box(self.image)
                    self.assertGreater(crop[0],0)
                    self.assertLessEqual(crop[0],840)
                    self.assertGreaterEqual(crop[2],1140)

    def test_failed_models_preserve_legacy(self):
        with patch.object(subject_focus,"detect_faces",return_value=None), patch.object(subject_focus,"detect_subject",return_value=None), patch.object(ImagePipeline,"_detect_faces_opencv",return_value=[]):
            old=ImagePipeline((480,800),fit_mode="smart")._crop_box(self.image)
            new=ImagePipeline((480,800),fit_mode="smart",smart_focus_engine="onnx")._crop_box(self.image)
            self.assertEqual(old,new)

    def test_manual_and_contain_do_not_run_models(self):
        with patch.object(subject_focus,"detect_faces",side_effect=AssertionError), patch.object(subject_focus,"detect_subject",side_effect=AssertionError):
            ImagePipeline((480,800),fit_mode="smart",smart_focus_engine="onnx",focus_point=(.9,.5),crop_scale=.7)._crop_box(self.image)
            self.assertEqual(ImagePipeline((480,800),fit_mode="contain",smart_focus_engine="onnx")._crop_box(self.image),(0,0,1200,600))

    def test_face_nms_preserves_two_distinct_faces(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("NumPy only installed with OpenCV")
        boxes=np.array([[[.1,.1,.3,.3],[.11,.11,.31,.31],[.7,.1,.9,.3],[.4,.4,.5,.5]]])
        scores=np.array([[[.05,.95],[.1,.9],[.1,.9],[.6,.4]]])
        self.assertEqual(len(subject_focus._face_boxes(scores,boxes)),2)

    def test_saliency_empty_and_invalid_are_rejected(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("NumPy only installed with OpenCV")
        mask=np.zeros((1,1,320,320))
        self.assertIsNone(subject_focus._salient_box(mask))
        mask[:,:,50:250,220:300]=.95
        box=subject_focus._salient_box(mask)
        self.assertGreater(box[0],.6)
        self.assertLess(box[1],.2)
        self.assertGreater(box[2],.9)
        self.assertGreater(box[3],.75)
