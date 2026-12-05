import os


class SeaweedConfig:
    """
    Central configuration for SeaweedFS.
    Defines endpoints + all system buckets in one place.
    """

    def __init__(self):

        # CONNECTION CONFIG

        self.endpoint = os.getenv("SEAWEED_ENDPOINT", "http://daaradji_seaweedfs:8333")
        self.access_key = os.getenv("SEAWEED_ACCESS_KEY", "cons")
        self.secret_key = os.getenv("SEAWEED_SECRET_KEY", "cons-secret")
        self.secure = os.getenv("SEAWEED_SECURE", "False").lower() == "true"
        self.region = os.getenv("SEAWEED_REGION", "us-east-1")

        # BUCKET STATE (SYSTEM DESIGN)

        self.main_bucket = os.getenv("SEAWEED_BUCKET", "dash-storage")
        self.evaluation_bucket = os.getenv("SEAWEED_EVALUATIONS_BUCKET", "evaluations")
        self.courses_pdf_bucket = os.getenv("SEAWEED_COURSES_PDF_BUCKET", "courses-pdf")
        self.courses_video_bucket = os.getenv("SEAWEED_COURSES_VIDEO_BUCKET", "courses-video")
        self.images_bucket = os.getenv("SEAWEED_IMAGES_BUCKET", "images")
        self.logs_bucket = os.getenv("SEAWEED_LOGS_BUCKET", "logs")
        self.backups_bucket = os.getenv("SEAWEED_BACKUPS_BUCKET", "backups")

        # VALIDATION

        self._validate()

    def _validate(self):
        """
        Ensure required configuration exists.
        """
        if not self.endpoint:
            raise ValueError("SEAWEED_ENDPOINT is missing")

        if not self.access_key:
            raise ValueError("SEAWEED_ACCESS_KEY is missing")

        if not self.secret_key:
            raise ValueError("SEAWEED_SECRET_KEY is missing")

        if not self.main_bucket:
            raise ValueError("SEAWEED_BUCKET is missing")


    # BUCKET STATE ACCESS

    def get_all_buckets(self):
        """
        Returns all buckets that should exist in SeaweedFS.
        Used by bootstrap_flask initializer.
        """
        return [
            self.main_bucket,
            self.main_bucket,
            self.evaluation_bucket,
            self.courses_pdf_bucket,
            self.courses_video_bucket,
            self.images_bucket,
            self.logs_bucket,
            self.backups_bucket,
            self.logs_bucket,
            self.backups_bucket,
        ]

    def get_pipeline_buckets(self):
        """
        Only data pipeline buckets.
        """
        return [
            # self.raw_bucket,
        ]

    def get_ml_buckets(self):
        """
        Only ML-related storage.
        """
        return [
            # self.models_bucket,
            # self.checkpoints_bucket,
            # self.datasets_bucket,
        ]

    def get_system_buckets(self):
        """
        System/infra buckets.
        """
        return [
            self.logs_bucket,
            self.backups_bucket,
        ]

    def __repr__(self):
        return f"<SeaweedConfig endpoint={self.endpoint} main_bucket={self.main_bucket}>"