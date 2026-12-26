"""Follow live LAN observations through the public printer and job routes."""

import asyncio


async def read(api, headers, path):
    response = await api.get(f"/api/v1/{path}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def observed_job(api, headers, printer_id, state):
    async with asyncio.timeout(15):
        while True:
            jobs = await read(api, headers, f"printers/{printer_id}/jobs")
            if jobs and jobs[0]["state"] == state:
                (job,) = jobs
                return job
            await asyncio.sleep(0.1)
