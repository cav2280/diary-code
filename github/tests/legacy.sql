CREATE TABLE plan (
	id SERIAL NOT NULL, 
	title VARCHAR(200), 
	start VARCHAR(10), 
	"end" VARCHAR(10), 
	priority VARCHAR(20), 
	criterion TEXT, 
	minutes INTEGER, 
	improvement TEXT, 
	previous INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(previous) REFERENCES plan (id)
);
CREATE TABLE task (
	id SERIAL NOT NULL, 
	plan_id INTEGER, 
	title VARCHAR(200), 
	due VARCHAR(10), 
	priority VARCHAR(20), 
	tags VARCHAR(200), 
	minutes INTEGER, 
	done BOOLEAN, 
	deleted BOOLEAN, 
	PRIMARY KEY (id), 
	FOREIGN KEY(plan_id) REFERENCES plan (id)
);
CREATE TABLE version (
	id SERIAL NOT NULL, 
	plan_id INTEGER, 
	snapshot JSON, 
	PRIMARY KEY (id), 
	FOREIGN KEY(plan_id) REFERENCES plan (id)
);
CREATE TABLE log (
	id SERIAL NOT NULL, 
	task_id INTEGER, 
	start VARCHAR(25), 
	"end" VARCHAR(25), 
	minutes INTEGER, 
	blocker TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(task_id) REFERENCES task (id)
);
