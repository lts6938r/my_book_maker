import time

from persistence.database import SQLiteDatabase
from persistence.recovery import TaskRecovery
from persistence.repository import TaskRepository
from persistence.startup import TaskStartup
from task_system import Task, TaskQueue, TaskStatus


def make_task(task_id: str) -> Task:
    return Task(
        task_id=task_id,
        book_id=f"book-{task_id}",
        total_chapters=1,
    )


def test_task_can_be_persisted(tmp_path):
    db_path = tmp_path / "tasks.db"
    db = SQLiteDatabase(path=db_path)
    db.initialize()

    repository = TaskRepository(database=db)

    task = make_task("task-1")

    assert repository.save_task(task) is True

    record = repository.get_task("task-1")

    assert record is not None
    assert record["task_id"] == "task-1"
    assert record["status"] == "PENDING"
    assert record["retry_count"] == 0


def test_duplicate_task_id_is_not_inserted(tmp_path):
    db_path = tmp_path / "tasks.db"
    db = SQLiteDatabase(path=db_path)
    db.initialize()

    repository = TaskRepository(database=db)

    task1 = make_task("task-1")
    task2 = make_task("task-1")

    assert repository.save_task(task1) is True
    assert repository.save_task(task2) is False


def test_running_task_is_recovered_as_retrying(tmp_path):
    db_path = tmp_path / "tasks.db"
    db = SQLiteDatabase(path=db_path)
    db.initialize()

    repository = TaskRepository(database=db)

    task = make_task("task-1")

    repository.save_task(task)

    repository.update_status(
        task_id="task-1",
        status="RUNNING",
        updated_at=time.time(),
        started_at=time.time(),
    )

    recovery = TaskRecovery(repository)

    recovered = recovery.recover()

    assert recovered == 1

    record = repository.get_task("task-1")

    assert record is not None
    assert record["status"] == "RETRYING"


def test_startup_loads_interrupted_tasks(tmp_path):
    db_path = tmp_path / "tasks.db"
    db = SQLiteDatabase(path=db_path)
    db.initialize()
    repository = TaskRepository(database=db)

    task = make_task("task-1")

    repository.save_task(task)

    repository.update_status(
        task_id="task-1",
        status="RUNNING",
        updated_at=time.time(),
        started_at=time.time(),
    )

    queue = TaskQueue()

    startup = TaskStartup(
        repository=repository,
        queue=queue,
    )

    loaded = startup.recover()

    assert loaded == 1

    recovered_task = queue.dequeue(timeout=0.1)

    assert recovered_task is not None
    assert recovered_task.task_id == "task-1"
    assert recovered_task.status == TaskStatus.RETRYING

    queue.task_done()


def test_startup_does_not_load_success_tasks(tmp_path):
    db_path = tmp_path / "tasks.db"
    db = SQLiteDatabase(path=db_path)
    db.initialize()
    repository = TaskRepository(database=db)

    task = make_task("task-1")

    repository.save_task(task)

    repository.update_status(
        task_id="task-1",
        status="SUCCESS",
        updated_at=time.time(),
        completed_at=time.time(),
    )

    queue = TaskQueue()

    startup = TaskStartup(
        repository=repository,
        queue=queue,
    )

    loaded = startup.recover()

    assert loaded == 0
    assert queue.dequeue(timeout=0.05) is None