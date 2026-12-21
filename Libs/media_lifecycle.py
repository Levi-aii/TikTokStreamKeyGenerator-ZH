"""Own only one media subtree; never terminate the account window or node."""
import os
import secrets
import subprocess

if os.name == 'nt':
    import win32api
    import win32con
    import win32job


def spawn_media(command, **kwargs):
    job = None
    process = None
    if os.name == 'nt':
        job = win32job.CreateJobObject(None, 'TikTokMedia-' + secrets.token_hex(16))
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info['BasicLimitInformation']['LimitFlags'] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    try:
        process = subprocess.Popen(command, **kwargs)
        if job:
            handle = win32api.OpenProcess(
                win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid
            )
            try:
                win32job.AssignProcessToJobObject(job, handle)
            finally:
                handle.Close()
            process._tiktok_media_job = job
        return process
    except BaseException:
        if job:
            job.Close()
        if process and process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        raise


def stop_media_now(process):
    if process is None:
        return
    job = getattr(process, '_tiktok_media_job', None)
    if job is not None:
        win32job.TerminateJobObject(job, 1)
    elif process.poll() is None:
        process.terminate()


def close_media_job(process):
    job = getattr(process, '_tiktok_media_job', None) if process else None
    if job is not None:
        process._tiktok_media_job = None
        job.Close()
