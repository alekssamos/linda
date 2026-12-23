#include "bench.hpp"

#include <iostream>

int main(int argc, char** argv) {
	if (!bench::insideRig()) {
		std::cerr << "linda-bench: runs only inside tests/linux/rig\n";
		return 2;
	}
	std::string command = argc > 1 ? argv[1] : "";
	try {
		bench::Args args(argc, argv);
		try {
			if (command == "wait")
				bench::wait(args);
			else if (command == "fetch")
				bench::runFetch(args);
			else if (command == "mirror")
				bench::runMirror(args);
			else
				throw std::runtime_error("usage: linda-bench wait|fetch|mirror --title T ...");
		} catch (const std::exception& e) {
			std::cerr << "linda-bench " << command << ": " << e.what() << '\n';
			return 1;
		}
	} catch (const std::exception& e) {
		std::cerr << "linda-bench: " << e.what() << '\n';
		return 2;
	}
	return 0;
}
