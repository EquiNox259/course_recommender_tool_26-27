from locust import HttpUser, task, between

class CourseRecommenderUser(HttpUser):
    wait_time = between(1, 5)

    def on_start(self):
        r = self.client.post("/api/send-otp", json={"student_id": "25b2494"})
        if r.status_code != 200 or not r.json().get("bypassed"):
            self.environment.runner.quit()

    @task
    def recommend(self):
        payload = {
            "degree": "B.Tech.",
            "year": "2025",
            "department": "Computer Science and Engineering",
            "interest": "Machine Learning, Artificial Intelligence",
            "w_rrf": 1.0,
            "w_ps": 0.0,
            "manual_history": ""
        }
        with self.client.post("/api/recommend", json=payload, catch_response=True) as r:
            if r.status_code != 200 or "eligible" not in r.json():
                r.failure(f"bad response: {r.status_code}")